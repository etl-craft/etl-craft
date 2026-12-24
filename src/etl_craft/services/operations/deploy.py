"""``etl-craft deploy``: check and commit config, bundle and re-parse together, then load seeds.

With ``Artifacts.Store`` set, the caller uploads the project's files and deploy publishes them as
a bundle. Without a store, every step reads the project folder on this host, so the API refuses
a deploy there. One Engine DB transaction applies ``config/renames.csv`` and the config files
(a project kept in migrations has no ``config/``), publishes the bundle and re-parses every
pipeline against it; run admission in the project waits from its first check until it commits.
A refusal, a failed check or a failed publication rolls all of it back. Seed tables then load,
and the catalog is rebuilt. The re-parse compares a seed table this deploy loads with the
seed's own columns, which the table holds once loaded.

``plan`` checks the upload, the config changes and the renames and rolls them back; it
publishes, re-parses and loads nothing.
"""

from __future__ import annotations

import tempfile
from contextlib import AbstractContextManager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import ClassVar

from sqlalchemy.engine import Connection

from etl_craft.config import ConnectorConfig
from etl_craft.config.project import pinned_config
from etl_craft.core.enums import ActionName, ApiRole, RunStatus, Transport
from etl_craft.core.enums_config import PublishedPart
from etl_craft.core.enums_uploads import SeedStatus
from etl_craft.core.errors import UsageError
from etl_craft.engine import locks, standing_pauses
from etl_craft.engine.connection import read_snapshot
from etl_craft.engine.project_files import decode_files
from etl_craft.engine.repository.config_rows import SOURCE_COLUMNS
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.services import config_files
from etl_craft.services.config_files import ConfigSync, Publish
from etl_craft.services.operations import bundles
from etl_craft.services.operations.config_files import sync_folder
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.documents import DocsBuild, InternalDocs
from etl_craft.services.operations.pipeline_reparse import (
    ReparseInput,
    project_checks,
    reparse_on,
)
from etl_craft.services.operations.requests import Request
from etl_craft.services.operations.seeds import SeedLoad, apply_seeds, loading
from etl_craft.services.reparse_models import PipelineReparse
from etl_craft.services.seeds import Seed, discover
from etl_craft.services.warehouse_image import (
    WarehouseImage,
    declared_tables,
    file_tables,
    read_image,
)

CONNECTOR = "craft-connector.yml"


@dataclass(frozen=True, kw_only=True)
class DeployInput(Request):
    """The project's files, sent only when ``Artifacts.Store`` is set, mode and whether to plan."""

    MAX_BODY_BYTES: ClassVar[int] = bundles.PublishBundle.MAX_BODY_BYTES
    files: dict[str, str] = field(default_factory=dict, metadata={"audit": False})
    plan: bool = False
    only: PublishedPart = PublishedPart.BOTH


@dataclass(frozen=True)
class Deployment:
    """Each step's outcome; a step after a failed one did not run and stays empty."""

    SCHEMA: ClassVar[str] = "etl-craft/deploy/1"
    plan: bool
    bundle_id: str | None
    config: ConfigSync | None
    """The config files' merge, or ``None`` for a project without ``config/``."""
    seeds: tuple[str, ...] = ()
    """The seed tables the project declares, loaded or (in a plan) to be loaded."""
    seed_loads: tuple[SeedLoad, ...] = ()
    reparses: tuple[PipelineReparse, ...] = ()
    catalog: DocsBuild | None = None
    """The catalog rebuilt from the deployed metadata, once every earlier step succeeded."""
    published_part: PublishedPart = PublishedPart.BOTH
    """Which part this deploy changed (``BOTH``, ``CODE`` or ``CONNECTOR``)."""

    @property
    def failed(self) -> bool:
        """Whether a step failed, so the steps after it did not run."""
        return (
            (self.config is not None and self.config.failed)
            or any(load.status == SeedStatus.FAILED for load in self.seed_loads)
            or any(result.status == RunStatus.FAILED for result in self.reparses)
        )


def required_role(ctx: OperationContext, request: object) -> ApiRole:
    """Require an admin only when the publication changes the approved connection contract."""
    assert isinstance(request, DeployInput)
    if request.plan or (not request.files and request.only == PublishedPart.BOTH):
        return ApiRole.DEVELOPER
    if request.only == PublishedPart.CODE:
        return ApiRole.DEVELOPER
    if not request.files:
        return ApiRole.DEVELOPER
    return bundles.required_role(
        ctx, bundles.PublishBundle(files=request.files, published_part=request.only)
    )


def deploy(ctx: OperationContext, request: DeployInput) -> Deployment:
    """Commit the checked config, bundle and re-parse together, then load seeds."""
    store = bool(ctx.config.artifacts.store)
    _check_source(ctx, request, store=store)
    if not store:
        return _steps(ctx, request, ctx.config)
    merged = bundles.merge_with_published(ctx, request.files, request.only)
    merged_request = replace(request, files=merged)
    bundles.check_upload(ctx, bundles.PublishBundle(files=merged, published_part=request.only))
    with tempfile.TemporaryDirectory(prefix="etl-craft-deploy-") as scratch:
        root = _unpack(merged, Path(scratch))
        return _steps(ctx, merged_request, pinned_config(ctx.config, root / CONNECTOR, ctx.project))


class _RolledBackError(Exception):
    """Rolls back a deploy without config files whose re-parse failed."""


@dataclass
class _Publication:
    """Publish the upload (or the project folder) and re-parse it in the caller's transaction."""

    ctx: OperationContext
    config: ConnectorConfig
    staged: bundles.Staged | None
    image: WarehouseImage
    bundle_id: str | None = None
    reparses: tuple[PipelineReparse, ...] = ()

    def commit(self, conn: Connection) -> bool:
        """Publish and re-parse; whether every pipeline passed, so the transaction may commit."""
        seeds = loading(conn, replace(self.ctx, config=self.config), discover(self.config))
        if self.staged is not None:
            self.bundle_id = bundles.record(self.ctx, self.staged, conn).bundle_id
        pinned = project_checks(conn, self.ctx, self.bundle_id, seeds, self.image)
        checked = reparse_on(conn, self.ctx, ReparseInput(), checked=pinned)
        self.reparses = checked.reparses
        return not checked.failed

    def holding(self) -> AbstractContextManager[None]:
        """Hold the bundle lock; the warehouse was read before, so nothing here waits on it."""
        return locks.BUNDLES.hold(self.ctx.engine)

    def alone(self) -> bool:
        """Commit for a project without ``config/``, holding admission as the config apply does."""
        assert self.ctx.project_id is not None
        engine = self.ctx.engine
        try:
            with (
                locks.MIGRATE.hold(engine),
                self.holding(),
                selected_project(self.ctx.project_id),
                engine.begin() as conn,
            ):
                standing_pauses.lock_project(conn, self.ctx.project_id)
                if not self.commit(conn):
                    raise _RolledBackError
        except _RolledBackError:
            return False
        return True


def _check_source(ctx: OperationContext, request: DeployInput, *, store: bool) -> None:
    """Refuse files the deployment would not read, and a host folder the caller cannot see."""
    if not store and request.only != PublishedPart.BOTH:
        raise UsageError(
            f"project {ctx.project!r}: deploy --only {request.only.lower()} requires "
            "Artifacts.Store so code and connector are published separately; configure "
            "Artifacts.Store or run plain `etl-craft deploy`"
        )
    if store and not request.files and request.only != PublishedPart.CODE:
        raise UsageError(
            f"project {ctx.project!r}: deploy without files, but Artifacts.Store is set; expected "
            "the project's files to publish; run `etl-craft deploy` from the project folder"
        )
    if not store and request.files:
        raise UsageError(
            f"project {ctx.project!r}: deploy sent {len(request.files)} files, but this "
            "deployment has no Artifacts.Store, so it reads its own project folder; set "
            "Artifacts.Store to publish uploaded files, or deploy on the controller's host"
        )
    if not store and ctx.transport == Transport.HTTP:
        raise UsageError(
            f"project {ctx.project!r}: deploy over the API needs Artifacts.Store, since without "
            "one deploy reads the project folder on the server's host; configure Artifacts.Store"
        )


def _unpack(files: dict[str, str], root: Path) -> Path:
    """Write the checked upload to ``root``, as a publication would materialize it."""
    _, content = decode_files(files)
    for name, data in content.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def _steps(ctx: OperationContext, request: DeployInput, config: ConnectorConfig) -> Deployment:
    connector_only = request.only == PublishedPart.CONNECTOR
    folder = config_files.config_directory(config)
    seeds = () if connector_only else discover(config)
    if request.plan:
        synced = (
            sync_folder(ctx, folder, config, None, apply=False)
            if not connector_only and folder.is_dir()
            else None
        )
        return Deployment(
            True,
            None,
            synced,
            seeds=tuple(seed.target for seed in seeds),
            published_part=request.only,
        )
    # Store writes and warehouse reads come first, so no lock or transaction waits on them.
    staged = None
    if request.files:
        staged = bundles.stage(
            ctx, bundles.PublishBundle(files=request.files, published_part=request.only)
        )
    publication = _Publication(ctx, config, staged, _image(ctx, config, folder, seeds))
    synced = None
    if not connector_only and folder.is_dir():
        publish = Publish(publication.commit, publication.holding)
        synced = sync_folder(ctx, folder, config, None, apply=True, publish=publish)
        committed = synced.applied
    else:
        committed = publication.alone()
    bundle_id = publication.bundle_id if committed and staged else None
    if synced is not None and bundle_id is not None:
        synced = replace(synced, directory=f"bundle {bundle_id}")
    done = Deployment(
        False,
        bundle_id,
        synced,
        seeds=tuple(seed.target for seed in seeds),
        reparses=publication.reparses,
        published_part=request.only,
    )
    if done.failed or not committed:
        return done
    if seeds:
        done = replace(done, seed_loads=apply_seeds(replace(ctx, config=config), seeds).loads)
        if done.failed:
            return done
    return replace(done, catalog=_catalog(ctx))


def _image(
    ctx: OperationContext, config: ConnectorConfig, folder: Path, seeds: tuple[Seed, ...]
) -> WarehouseImage:
    """Read the tables the committed and the candidate definitions declare, and the seed checks.

    A table declared by neither before the transaction opens is refused there, not read.
    """
    assert ctx.project_id is not None
    with selected_project(ctx.project_id), read_snapshot(ctx.engine) as snapshot:
        tables = set(declared_tables(snapshot, config))
        if folder.is_dir():
            candidate = config_files.read_config_files(folder).rows.get(SOURCE_COLUMNS.file, {})
            tables |= file_tables(config, candidate)
        pending = loading(snapshot, replace(ctx, config=config), seeds)
        return read_image(snapshot, ctx.engine, config, tables, seeds, pending)


def _catalog(ctx: OperationContext) -> DocsBuild:
    """Rebuild the catalog, so its pages show what this deployment published."""
    from etl_craft.services.operations.actions import invoke

    built = invoke(ctx, ActionName.GENERATE_DOCS, InternalDocs())
    assert isinstance(built, DocsBuild)
    return built
