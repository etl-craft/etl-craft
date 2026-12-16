"""Validate Engine DB definitions against immutable project files and record the result."""

import json
import re
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import UTC, datetime

from sqlalchemy.engine import Connection

from etl_craft.config import ConnectorConfig
from etl_craft.core.enums import RunStatus
from etl_craft.core.enums_access import Governance
from etl_craft.core.errors import (
    ConditionError,
    EtlCraftError,
    PermissionDeniedError,
    ResourceNotFoundError,
)
from etl_craft.core.text import sha256_hex
from etl_craft.core.time import as_utc
from etl_craft.dialects.engine import for_engine
from etl_craft.engine import locks
from etl_craft.engine.bundles import Bundle
from etl_craft.engine.condition_edges import derive_edges
from etl_craft.engine.connection import read_snapshot
from etl_craft.engine.project_files import collect, decode_files
from etl_craft.engine.queries import statement
from etl_craft.engine.reparses import ReparseWrite, record
from etl_craft.services import lineage, validate
from etl_craft.services.doctor import Status
from etl_craft.services.operations.bundles import PublishBundle, publish
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.permissions import pipeline_access
from etl_craft.services.operations.requests import InternalRequest, Request
from etl_craft.services.reparse_changes import differences
from etl_craft.services.reparse_models import PipelineReparse, ReparseFinding
from etl_craft.services.reparse_models import ReparseResults as ReparseResults
from etl_craft.services.seeds import Seed
from etl_craft.services.warehouse_image import WarehouseImage

Checked = tuple[ConnectorConfig, str | None, ReparseFinding | None, list[validate.Finding]]
"""The pinned config, its bundle, any problem pinning it, and the warehouse findings."""


@dataclass(frozen=True, kw_only=True)
class ReparseInput(Request):
    """One pipeline, or every pipeline in the selected project.

    ``bundle`` (``latest`` or a bundle id) pins the definitions to that published bundle instead
    of freezing the controller host's project folder, as ``deploy`` does.
    """

    pipeline_code: str | None = None
    bundle: str | None = None


@dataclass(frozen=True, kw_only=True)
class InternalReparse(ReparseInput, InternalRequest):
    """A re-parse called by deployment or controller maintenance."""


def require_reparse_governance(ctx: OperationContext, request: ReparseInput) -> None:
    """Require RELAXED for standalone re-parse, including for an administrator."""
    assert ctx.project_id is not None
    with ctx.engine.connect() as conn:
        policy = conn.execute(
            statement(conn, "project_governance"), {"project_id": ctx.project_id}
        ).one()
    if policy.governance != Governance.RELAXED:
        raise PermissionDeniedError(
            f"project {ctx.project!r}, environment {policy.environment_type}: governance is "
            f"{policy.governance}; standalone pipeline re-parse requires RELAXED; "
            "use `etl-craft deploy` to re-parse during deployment"
        )


def history(ctx: OperationContext, request: ReparseInput) -> ReparseResults:
    """Read persisted outcomes without changing the current files or metadata."""
    with ctx.engine.connect() as conn:
        policy = pipeline_access(conn, ctx)
        rows = conn.execute(
            statement(conn, "reparse_history"),
            {"project_id": ctx.project_id, "pipeline_code": request.pipeline_code},
        ).all()
    return ReparseResults(
        tuple(
            PipelineReparse(
                int(row.reparse_id),
                row.pipeline_code,
                as_utc(row.reparsed_at),
                row.actor,
                RunStatus(row.status),
                row.metadata_version,
                row.bundle_id,
                tuple(ReparseFinding(**finding) for finding in json.loads(row.findings)),
                row.previous_version is None
                or (row.metadata_version, row.bundle_id)
                != (row.previous_version, row.previous_bundle),
                (),
                None if row.previous_time is None else as_utc(row.previous_time),
                None if row.previous_status is None else RunStatus(row.previous_status),
            )
            for row in rows
            if policy.permits(row.pipeline_code)
        )
    )


def reparse(ctx: OperationContext, request: ReparseInput) -> ReparseResults:
    """Publish checked bytes and capture the matching metadata under the config writer lock."""
    assert ctx.project_id is not None
    for_engine(ctx.engine).artifact_location(ctx.config)
    with locks.MIGRATE.hold(ctx.engine):
        return _reparse_locked(ctx, request)


def _reparse_locked(
    ctx: OperationContext, request: ReparseInput, *, missing_only: bool = False
) -> ReparseResults:
    assert ctx.project_id is not None
    with ctx.engine.connect() as reader:
        if not _reparse_targets(reader, ctx, request, missing_only, None):
            return ReparseResults(())
    config, bundle_id, bundle_problem = _project_bundle(ctx, None, request.bundle)
    with read_snapshot(ctx.engine) as snapshot:
        findings = validate.environment_findings(snapshot, ctx.engine, config)
    with ctx.engine.begin() as conn:
        return reparse_on(
            conn,
            ctx,
            request,
            missing_only=missing_only,
            checked=(config, bundle_id, bundle_problem, findings),
        )


def reparse_on(
    conn: Connection,
    ctx: OperationContext,
    request: ReparseInput,
    *,
    missing_only: bool = False,
    pipeline_ids: frozenset[int] | None = None,
    checked: Checked | None = None,
) -> ReparseResults:
    """Re-parse a stable image; callers hold MIGRATE/BUNDLES and own the writer."""
    assert ctx.project_id is not None
    outcomes = []
    pipelines = _reparse_targets(conn, ctx, request, missing_only, pipeline_ids)
    if not pipelines:
        return ReparseResults(())
    condition_failure = _derive_conditions(conn, ctx.project_id)
    if checked is None:
        checked = project_checks(conn, ctx, request.bundle)
    config, bundle_id, bundle_problem, environment = checked
    project_findings = _project_findings(conn, config, environment, request.pipeline_code)
    for pipeline_id, pipeline_code in pipelines:
        snapshot = conn.execute(
            statement(conn, "reparse_current"), {"pipeline_id": pipeline_id}
        ).scalar_one()
        findings = tuple(
            finding
            for where, finding in project_findings
            if where.partition(".")[0] == pipeline_code or where.startswith("source ")
        )
        findings += tuple(
            finding for finding in (condition_failure, bundle_problem) if finding is not None
        )
        changes, previous_time, previous_status = differences(
            conn, int(pipeline_id), snapshot, bundle_id
        )
        passed = not any(finding.failed for finding in findings)
        now = datetime.now(UTC)
        reparse_id = record(
            conn,
            ReparseWrite(
                ctx.project_id,
                int(pipeline_id),
                snapshot,
                bundle_id,
                tuple(asdict(finding) for finding in findings),
                now,
                passed,
            ),
        )
        outcomes.append(
            PipelineReparse(
                reparse_id,
                pipeline_code,
                now,
                ctx.actor.name,
                RunStatus.SUCCESS if passed else RunStatus.FAILED,
                sha256_hex(snapshot.encode()),
                bundle_id,
                findings,
                bool(changes) or previous_time is None,
                changes,
                previous_time,
                previous_status,
            )
        )
    return ReparseResults(tuple(outcomes))


def project_checks(
    conn: Connection,
    ctx: OperationContext,
    bundle: str | None,
    seeds: tuple[Seed, ...] = (),
    image: WarehouseImage | None = None,
) -> Checked:
    """Pin the bundle and check it against ``image``, the warehouse read before the transaction.

    Without an image the warehouse is read now, inside the caller's transaction.

    ``seeds`` are the seed tables the caller loads after committing: their declared columns stand
    in for the warehouse's.
    """
    config, bundle_id, bundle_problem = _project_bundle(ctx, conn, bundle)
    environment = validate.environment_findings(conn, ctx.engine, config, seeds, image)
    return config, bundle_id, bundle_problem, environment


def _derive_conditions(conn: Connection, project_id: int) -> ReparseFinding | None:
    try:
        derive_edges(conn, project_id)
    except ConditionError as error:
        pipeline = "START_CONDITION" in str(error)
        column = "START_CONDITION" if pipeline else "RUN_CONDITION"
        filename = "pipelines.csv" if pipeline else "tasks.csv"
        return ReparseFinding(
            f"Engine DB ({filename})",
            None,
            str(error),
            str(error),
            f"Correct {column} and deploy or re-parse again.",
        )
    return None


def _reparse_targets(
    conn: Connection,
    ctx: OperationContext,
    request: ReparseInput,
    missing_only: bool,
    pipeline_ids: frozenset[int] | None,
) -> Sequence[tuple[int, str]]:
    rows = conn.execute(
        statement(conn, "reparse_pipelines"),
        {
            "project_id": ctx.project_id,
            "pipeline_code": request.pipeline_code,
            "missing_only": missing_only,
        },
    )
    pipelines = [
        (int(row.pipeline_id), str(row.pipeline_code))
        for row in rows
        if pipeline_ids is None or row.pipeline_id in pipeline_ids
    ]
    if not pipelines and request.pipeline_code is not None:
        raise ResourceNotFoundError(
            f"pipeline {request.pipeline_code!r}: no active pipeline in project "
            f"{ctx.project!r}; select an active pipeline shown by `etl-craft pipelines`"
        )
    return pipelines


def _project_bundle(
    ctx: OperationContext,
    connection: Connection | None,
    selector: str | None = None,
) -> tuple[ConnectorConfig, str | None, ReparseFinding | None]:
    """Check the existing publication contract and freeze bytes once per project re-parse."""
    bundle_id = None
    config = ctx.config
    bundle_problem = None
    try:
        if selector is not None:
            with ctx.engine.connect() if connection is None else nullcontext(connection) as conn:
                chosen = Bundle.select(conn, ctx.project_id, selector)
            config = chosen.config(config)
            return config, chosen.bundle_id, None
        files = collect(config.project_dir)
        manifest, _ = decode_files(files)
        with ctx.engine.connect() if connection is None else nullcontext(connection) as conn:
            latest = conn.execute(
                statement(conn, "bundle_latest"), {"project_id": ctx.project_id}
            ).scalar_one_or_none()
            previous = None if latest is None else Bundle.load(conn, latest)
        location = for_engine(ctx.engine).artifact_location(config)
        if (
            previous is not None
            and dict(previous.files) == manifest
            and previous.store == location
            and previous.profile == config.artifacts.profile
        ):
            bundle_id = previous.bundle_id
        else:
            bundle_id = publish(ctx, PublishBundle(files=files), connection=connection).bundle_id
        with ctx.engine.connect() if connection is None else nullcontext(connection) as conn:
            bundle = Bundle.load(conn, bundle_id)
        config = bundle.config(config)
    except EtlCraftError as error:
        bundle_problem = ReparseFinding(
            str(config.config_path),
            None,
            str(error),
            str(error),
            "Correct the named project file or store and run `etl-craft pipelines re-parse`.",
        )
    return config, bundle_id, bundle_problem


def _project_findings(
    conn: Connection,
    config: ConnectorConfig,
    environment: list[validate.Finding],
    pipeline_code: str | None = None,
) -> tuple[tuple[str, ReparseFinding], ...]:
    """Run checks on the derived graph, adding the already checked warehouse findings.

    With ``pipeline_code`` the checks and the lineage cover that pipeline's tasks and the writers
    its SELECTs depend on; its findings are the same as a whole-project pass would give it.
    """
    report = validate.validate_on(conn, config, pipeline_code)
    found = [
        (finding.where, _validation_finding(finding))
        for finding in (*report.findings, *environment)
    ]
    try:
        for task in lineage.collect(conn, config, record=False, pipeline_code=pipeline_code):
            if task.error is not None:
                found.append(
                    (
                        task.task,
                        ReparseFinding(
                            f"Engine DB: {task.task}",
                            None,
                            task.task,
                            task.error,
                            "Declare source columns or correct the named SQL, then re-parse again.",
                            False,
                        ),
                    )
                )
    except EtlCraftError as error:
        found.append(
            (
                "source lineage",
                ReparseFinding(
                    "Engine DB: lineage",
                    None,
                    str(error),
                    str(error),
                    "Correct the named definition and run `etl-craft pipelines re-parse`.",
                ),
            )
        )
    return tuple(found)


def _validation_finding(finding: validate.Finding) -> ReparseFinding:
    """Preserve real script locations; database rows have no invented physical line number."""
    source = re.search(r"SCRIPT_FILE=['\"]([^'\"]+)['\"]", finding.message)
    line = re.search(r"\bline (\d+)", finding.message, re.IGNORECASE)
    return ReparseFinding(
        source[1] if source is not None else f"Engine DB: {finding.where}",
        int(line[1]) if line is not None else None,
        finding.message,
        finding.message,
        finding.message.partition("; remedy: ")[2]
        or "Correct the named metadata or project file and run `etl-craft pipelines re-parse`.",
        finding.status == Status.FAIL,
    )


def initialize_missing(ctx: OperationContext) -> ReparseResults:
    """Establish upgrade baselines without replacing any seeded successful version."""
    from etl_craft.core.actor import acting_as
    from etl_craft.core.enums import ActionName
    from etl_craft.engine.audit import ActionRequest

    assert ctx.project_id is not None
    for_engine(ctx.engine).artifact_location(ctx.config)
    with acting_as(ctx.actor), locks.MIGRATE.hold(ctx.engine):
        with ctx.engine.connect() as conn:
            missing = conn.execute(
                statement(conn, "reparse_pipelines"),
                {"project_id": ctx.project_id, "pipeline_code": None, "missing_only": True},
            ).first()
        if missing is None:
            return ReparseResults(())
        ActionRequest(
            ActionName.PIPELINE_REPARSE,
            {"upgrade": True},
            datetime.now(UTC),
            actor=ctx.actor,
            engine=ctx.engine,
            project_id=ctx.project_id,
        ).record()
        return _reparse_locked(ctx, ReparseInput(), missing_only=True)
