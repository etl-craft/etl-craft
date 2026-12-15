"""``etl-craft config``: plan and export the project's config files as the caller.

``deploy`` applies them, through :func:`sync_folder`.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.engine import Connection

from etl_craft.config import ConnectorConfig
from etl_craft.core.conditions import Scope, parse
from etl_craft.core.enums import ActionName, ApiRole, Transport
from etl_craft.core.enums_access import Permission
from etl_craft.core.errors import (
    ConditionError,
    PermissionDeniedError,
    ResourceNotFoundError,
    UsageError,
)
from etl_craft.core.time import as_utc
from etl_craft.engine.bundles import Bundle
from etl_craft.engine.queries import statement
from etl_craft.services import config_files
from etl_craft.services.config_models import TagAccessChange
from etl_craft.services.operations.authorization import allows
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.permissions import (
    condition_visibility,
    pipeline_access,
    project_permission,
    require_project,
)
from etl_craft.services.operations.requests import Request
from etl_craft.services.operations.tag_access import tag_access_changes


@dataclass(frozen=True, kw_only=True)
class ConfigDirectory(Request):
    """The config files' folder (``config/`` in the project directory unless given), or a bundle.

    ``bundle`` is ``latest`` or a published bundle's id: the files are that bundle's ``config/``,
    so a caller with no access to the host, such as CI, applies exactly what it published.
    """

    config_dir: Path | None = None
    bundle: str | None = None

    def __post_init__(self) -> None:
        """Refuse two sources for one set of files."""
        if self.bundle is not None and self.config_dir is not None:
            raise UsageError(
                f"config_dir={str(self.config_dir)!r} with bundle={self.bundle!r}; expected one "
                "source of config files; give a folder on this host, or a published bundle"
            )


@dataclass(frozen=True, kw_only=True)
class ConfigExportInput(ConfigDirectory):
    """Where to write the ``CFG_`` rows, whether to overwrite, and as of when."""

    force: bool = False
    as_of: str | None = None


def required_role(ctx: OperationContext, request: object) -> ApiRole:
    """Require the publishing role to read a published bundle's definitions."""
    assert isinstance(request, ConfigDirectory)
    return ApiRole.DEVELOPER if request.bundle is not None else ApiRole.VIEWER


def _config_folder(
    ctx: OperationContext, request: ConfigDirectory
) -> tuple[Path, str | None, ConnectorConfig]:
    """Resolve the folder to read, the bundle id it came from, and the config that validates it.

    A bundle's rows are validated against the bundle's own script files, never the host's.
    """
    if request.bundle is None:
        if ctx.transport == Transport.HTTP:
            raise UsageError(
                "config over the API reads a published bundle: expected bundle=latest or a "
                "bundle id, since a folder is a path on the server's host; run `etl-craft "
                "deploy`, then `etl-craft config plan --bundle latest`"
            )
        return config_files.config_directory(ctx.config, request.config_dir), None, ctx.config
    with ctx.engine.connect() as conn:
        bundle = Bundle.select(conn, ctx.project_id, request.bundle)
    root = bundle.materialize(ctx.config)
    folder = root / config_files.CONFIG_DIRNAME
    if not folder.is_dir():
        raise UsageError(
            f"bundle {bundle.bundle_id}: no config/ folder; expected the project's config files "
            "in the published project; add config/ and publish the project again"
        )
    return folder, bundle.bundle_id, bundle.config(ctx.config)


def plan_config(ctx: OperationContext, request: ConfigDirectory) -> config_files.ConfigSync:
    """Load the config files, validate the result and roll it back: what ``apply`` would do."""
    return _sync(ctx, request, apply=False)


def _sync(
    ctx: OperationContext, request: ConfigDirectory, *, apply: bool
) -> config_files.ConfigSync:
    target, bundle_id, config = _config_folder(ctx, request)
    return sync_folder(ctx, target, config, bundle_id, apply=apply)


def sync_folder(
    ctx: OperationContext,
    folder: Path,
    config: ConnectorConfig,
    bundle_id: str | None,
    *,
    apply: bool,
    publish: config_files.Publish | None = None,
) -> config_files.ConfigSync:
    """Merge (or plan) one folder's config files; tag effects use the validating snapshot.

    ``publish`` commits with the merged config, once it validates.
    """
    from etl_craft.services.operations.renames import apply_declared

    files = config_files.read_config_files(folder)
    changes: list[TagAccessChange] = []

    def authorize(conn: Connection, completed: config_files.ConfigFiles) -> None:
        check_dependencies(conn, completed, ctx=ctx)
        changes.extend(tag_access_changes(conn, ctx, completed))

    done = config_files.sync_config(
        ctx.engine,
        config,
        files,
        apply=apply,
        hooks=config_files.SyncHooks(
            authorize=authorize,
            condition_visibility=lambda conn: condition_visibility(conn, ctx),
            renames=lambda conn, read: apply_declared(conn, ctx, read),
            publish=publish,
        ),
    )
    from etl_craft.engine.standing_pauses import current

    with ctx.engine.connect() as conn:
        pipelines = conn.execute(
            statement(conn, "reparse_pipelines"),
            {
                "project_id": ctx.project_id,
                "pipeline_code": None,
                "missing_only": False,
            },
        ).all()
        pauses = tuple(
            pause
            for pipeline in pipelines
            for pause in current(conn, pipeline.pipeline_id)
            if pause.active(datetime.now(UTC))
        )
    where = done.directory if bundle_id is None else f"bundle {bundle_id}"
    return replace(done, directory=where, tag_access_changes=tuple(changes), task_pauses=pauses)


def export_config(ctx: OperationContext, request: ConfigExportInput) -> config_files.ConfigExport:
    """Write the ``CFG_`` rows as config files: as they are now, or as of a moment.

    ``as_of`` is a ``pipeline_run_id``, meaning the moment that run started, or an ISO 8601
    time; a time without a zone is UTC.
    """
    with ctx.engine.connect() as conn:
        policy = pipeline_access(conn, ctx)
        if any(not policy.permits(code) for code in policy.roles):
            raise PermissionDeniedError(
                f"account {ctx.actor.name!r}: project {ctx.project!r} config export requires "
                "CAN_VIEW on every pipeline to export the full state; ask its project manager "
                "for the missing permissions or ask the manager to export it"
            )
    if request.bundle is not None:
        raise UsageError(
            f"bundle={request.bundle!r}; export writes files on this host and takes no bundle; "
            "give config_dir, or omit bundle"
        )
    target = config_files.config_directory(ctx.config, request.config_dir)
    moment = None if request.as_of is None else resolve_as_of(ctx, request.as_of)
    return config_files.export_config(
        ctx.engine,
        target,
        overwrite=request.force,
        as_of=moment,
        config=ctx.config,
        project_code=ctx.project,
    )


def resolve_as_of(ctx: OperationContext, as_of: str) -> datetime:
    """Resolve the shared run-id or ISO timestamp selector to UTC."""
    written = as_of.strip()
    if written.isdigit():
        with ctx.engine.connect() as conn:
            code = conn.execute(
                statement(conn, "api_run_code"), {"run_id": int(written)}
            ).scalar_one_or_none()
            allowed = code is not None and pipeline_access(conn, ctx).permits(code)
            started = (
                conn.execute(
                    statement(conn, "pipeline_run_start"), {"pipeline_run_id": int(written)}
                ).scalar_one_or_none()
                if allowed
                else None
            )
        if started is None:
            raise ResourceNotFoundError(
                f"`as_of` {written}: no pipeline run has pipeline_run_id {written}; give an "
                "existing run id or a time such as 2026-10-11T08:00:00Z"
            )
        return as_utc(started)
    try:
        return as_utc(datetime.fromisoformat(written))
    except ValueError:
        raise UsageError(
            f"`as_of` {written!r} is neither a pipeline_run_id nor an ISO 8601 time such as "
            "2026-10-11T08:00:00Z"
        ) from None


def check_dependencies(
    conn: Connection, files: config_files.ConfigFiles, *, ctx: OperationContext
) -> None:
    """Recheck deployment rights and upstream project access before publishing file changes."""
    if not allows(ctx, ActionName.DEPLOY, ConfigDirectory(), conn=conn):
        require_project(conn, ctx, Permission.CAN_MANAGE)
    for filename, column, row, code, position in _upstream_projects(files):
        if code == ctx.project:
            continue
        upstream = conn.execute(statement(conn, "project_by_code"), {"code": code}).one_or_none()
        visible = (
            upstream is not None
            and project_permission(
                conn, replace(ctx, project=str(code), project_id=int(upstream.project_id))
            )
            is not None
        )
        if not visible:
            raise ResourceNotFoundError(
                f"{filename} line {row.line}, column {column} position {position}: "
                f"project {ctx.project!r} declares upstream project "
                f"{code!r}, which is missing or not permitted; "
                "expected CAN_VIEW on the upstream "
                "project; ask its project manager or a deployment administrator for access"
            )


def _upstream_projects(
    files: config_files.ConfigFiles,
) -> Iterator[tuple[str, str, config_files.FileRow, str, int]]:
    """Yield each other project a submitted condition names."""
    for filename, column, scope, parts in (
        ("pipelines.csv", "START_CONDITION", Scope.PIPELINE, 2),
        ("tasks.csv", "RUN_CONDITION", Scope.TASK, 3),
    ):
        for row in files.rows.get(filename, {}).values():
            text = str(row.values.get(column) or "").strip()
            if not row.active or not text:
                continue
            try:
                condition = parse(text, scope)
            except ConditionError:
                continue  # validation reports the unparsable condition with its position
            projects = {
                ref.parts[0]: ref.position
                for ref in reversed(condition.refs)
                if len(ref.parts) == parts
            }
            for code, position in projects.items():
                yield filename, column, row, code, position
