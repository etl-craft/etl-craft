"""Publish reviewed project bytes once through the same developer action on CLI and API."""

import base64
import json
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar
from uuid import uuid4

from sqlalchemy import event
from sqlalchemy.engine import Connection, Engine

from etl_craft.config import ConnectorConfig
from etl_craft.config.project import connection_sha256, pinned_config, project_config
from etl_craft.core.actor import current_actor
from etl_craft.core.enums import ApiRole, YesNo
from etl_craft.core.enums_config import PublishedPart
from etl_craft.core.errors import ConfigurationError, PermissionDeniedError, UsageError
from etl_craft.core.text import sha256_hex
from etl_craft.dialects.engine import for_engine
from etl_craft.engine import locks
from etl_craft.engine.artifacts import ArtifactStore
from etl_craft.engine.bundles import Bundle
from etl_craft.engine.project_files import MAX_BYTES, decode_files
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.pipelines import current_project_id, selected_project
from etl_craft.handlers.registry import TaskContext
from etl_craft.services.operations.agent_models import AgentTask
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.requests import Request


@dataclass(frozen=True, kw_only=True)
class PublishBundle(Request):
    """An upload contains file bytes, never paths to files on an API host."""

    MAX_BODY_BYTES: ClassVar[int] = MAX_BYTES * 2
    files: dict[str, str] = field(metadata={"audit": False})
    published_part: PublishedPart = PublishedPart.BOTH


@dataclass(frozen=True)
class BundleView:
    """Publication identity and hashes, shared by API and CLI."""

    SCHEMA: ClassVar[str] = "etl-craft/bundle/1"
    bundle_id: str
    files: dict[str, str]
    published_part: PublishedPart = PublishedPart.BOTH
    created_by: str = ""


def merge_with_published(
    ctx: OperationContext, files: dict[str, str], only: PublishedPart
) -> dict[str, str]:
    """Combine a partial deploy upload with the project's last published counterpart."""
    if only == PublishedPart.BOTH:
        return dict(files)
    project_id = ctx.project_id if ctx.project_id is not None else current_project_id("deploy")
    with ctx.engine.connect() as conn:
        latest_id = conn.execute(
            statement(conn, "bundle_latest"), {"project_id": project_id}
        ).scalar_one_or_none()
        latest = Bundle.load(conn, str(latest_id)) if latest_id is not None else None
    if only == PublishedPart.CODE:
        if latest is None or "craft-connector.yml" not in latest.files:
            raise ConfigurationError(
                f"project {ctx.project!r}: no published connector found for a code-only deploy; "
                "expected a previously published craft-connector.yml; have an administrator "
                "deploy the connector first with `etl-craft deploy --only connector`"
            )
        connector_b64 = base64.b64encode(latest.read(ctx.config, "craft-connector.yml")).decode(
            "ascii"
        )
        merged = {name: data for name, data in files.items() if name != "craft-connector.yml"}
        merged["craft-connector.yml"] = connector_b64
        return merged
    if "craft-connector.yml" not in files:
        raise UsageError(
            f"project {ctx.project!r}: connector-only deploy is missing craft-connector.yml; "
            "expected craft-connector.yml in the upload; deploy from the connector folder"
        )
    merged = {"craft-connector.yml": files["craft-connector.yml"]}
    if latest is not None:
        reader = latest.reader(ctx.config)
        for name in sorted(latest.files):
            if name != "craft-connector.yml":
                merged[name] = base64.b64encode(reader(name)).decode("ascii")
    return merged


def check_upload(
    ctx: OperationContext, request: PublishBundle
) -> tuple[dict[str, str], dict[str, bytes], str]:
    """Decode and validate one upload, returning its unresolved connection contract hash."""
    manifest, content = decode_files(request.files)
    with tempfile.TemporaryDirectory(prefix="etl-craft-publish-") as scratch:
        config_file = Path(scratch) / "craft-connector.yml"
        config_file.write_bytes(content["craft-connector.yml"])
        digest = connection_sha256(config_file)
        declared = project_config(ctx.config, config_file).project
        if declared and declared != ctx.project:
            raise ConfigurationError(
                f"craft-connector.yml: Orchestration.Project={declared!r} conflicts with "
                f"selected project={ctx.project!r}; publish the selected project's own folder"
            )
    return manifest, content, digest


def required_role(ctx: OperationContext, request: object) -> ApiRole:
    """Require an admin only when a publication changes the approved connection contract."""
    assert isinstance(request, PublishBundle)
    if ctx.role == ApiRole.ADMIN:
        return ApiRole.DEVELOPER
    _, _, digest = check_upload(ctx, request)
    with ctx.engine.connect() as conn:
        approved = conn.execute(
            statement(conn, "bundle_approved_connection"),
            {"project_id": ctx.project_id or current_project_id()},
        ).scalar_one_or_none()
    return ApiRole.DEVELOPER if approved == digest else ApiRole.ADMIN


@dataclass(frozen=True)
class Staged:
    """A checked upload whose objects are already in the store, ready to record."""

    manifest: dict[str, str]
    content: dict[str, bytes]
    connections: str
    location: str
    published_part: PublishedPart = PublishedPart.BOTH


def stage(ctx: OperationContext, request: PublishBundle) -> Staged:
    """Check an upload and write its objects; unrecorded content-addressed objects are inert."""
    location = for_engine(ctx.engine).artifact_location(ctx.config)
    manifest, content, connections = check_upload(ctx, request)
    store = ArtifactStore(ctx.config, location, ctx.config.artifacts.profile)
    for name, digest in manifest.items():
        store.write(digest, content[name])
    return Staged(manifest, content, connections, location, request.published_part)


def publish(
    ctx: OperationContext, request: PublishBundle, *, connection: Connection | None = None
) -> BundleView:
    """Publish checked bytes; a supplied transaction already holds the BUNDLES lock."""
    if connection is not None:
        return record(ctx, stage(ctx, request), connection)
    with locks.BUNDLES.hold(ctx.engine):
        staged = stage(ctx, request)
        with ctx.engine.begin() as conn:
            return record(ctx, staged, conn)


def record(ctx: OperationContext, staged: Staged, conn: Connection) -> BundleView:
    """Record a staged bundle in the caller's transaction, which holds the BUNDLES lock."""
    project_id = ctx.project_id if ctx.project_id is not None else current_project_id("publish")
    bundle_id = sha256_hex(uuid4().bytes)
    recorded = json.dumps(
        {
            "schema": "etl-craft/bundle-manifest/1",
            "files": staged.manifest,
            "store": staged.location,
            "profile": ctx.config.artifacts.profile,
        },
        sort_keys=True,
    )
    warehouse_limit = project_config_from_content(ctx, staged.content).max_warehouse_queries
    with selected_project(project_id):
        approved = conn.execute(
            statement(conn, "bundle_approved_connection"),
            {"project_id": project_id},
        ).scalar_one_or_none()
        if ctx.role != ApiRole.ADMIN and approved != staged.connections:
            raise PermissionDeniedError(
                f"project {ctx.project!r}: connection contract changed since admission; "
                "expected the latest admin-approved definitions; ask an admin to publish "
                "this connection contract before retrying"
            )
        conn.execute(
            statement(conn, "bundle_insert"),
            {
                "bundle_id": bundle_id,
                "project_id": project_id,
                "manifest": recorded,
                "connections": staged.connections,
                "approved": YesNo.YES,
                "warehouse_limit": warehouse_limit,
                "published_part": staged.published_part,
                "actor": current_actor().name,
                "now": datetime.now(UTC),
            },
        )
    event.listen(conn, "commit", lambda done: _enable_bundles(done.engine), once=True)
    return BundleView(bundle_id, staged.manifest, staged.published_part, current_actor().name)


def _enable_bundles(engine: Engine) -> None:
    """Make run creation require a bundle once one is committed."""
    engine.update_execution_options(bundles_enabled=True)


def project_config_from_content(
    ctx: OperationContext, content: dict[str, bytes]
) -> ConnectorConfig:
    """Parse uploaded project settings once without retaining its temporary path."""
    with tempfile.TemporaryDirectory(prefix="etl-craft-config-") as scratch:
        path = Path(scratch) / "craft-connector.yml"
        path.write_bytes(content["craft-connector.yml"])
        return pinned_config(ctx.config, path, ctx.project)


BATCH_BYTES = 8 * 1024 * 1024
"""File bytes one bundle answer carries before the agent asks again for the rest."""


def file_reply(
    bundle: Bundle, config: ConnectorConfig, paths: tuple[str, ...]
) -> dict[str, object]:
    """Return hashes, or the requested files in order up to the batch size (at least one)."""
    if not paths:
        return {
            "bundle_id": bundle.bundle_id,
            "project": bundle.project,
            "files": dict(bundle.files),
        }
    read = bundle.reader(config)
    content: dict[str, str] = {}
    size = 0
    for path in paths:
        if content and size >= BATCH_BYTES:
            break
        data = read(path)
        size += len(data)
        content[path] = base64.b64encode(data).decode("ascii")
    return {"content": content}


def bundle_report(
    ctx: OperationContext, task: TaskContext, request: AgentTask
) -> dict[str, object]:
    """Serve only the bundle already resolved from the token's fenced task context."""
    if task.bundle_id is None:
        raise ConfigurationError(
            f"attempt {request.attempt_id}: no pinned bundle; expected a published project; "
            "publish a bundle and start a new run"
        )
    with ctx.engine.connect() as conn:
        bundle = Bundle.load(conn, task.bundle_id)
    return file_reply(bundle, ctx.config, request.bundle_paths)
