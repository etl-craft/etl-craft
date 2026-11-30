"""Public version information without host identities or connection details."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib.metadata import metadata
from typing import TYPE_CHECKING, ClassVar

from sqlalchemy.engine import Connection, Engine, Row

from etl_craft import __version__
from etl_craft.core.errors import MetadataError
from etl_craft.core.time import as_utc
from etl_craft.engine.connection import read_snapshot
from etl_craft.engine.queries import statement
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.requests import NoInput

if TYPE_CHECKING:
    from etl_craft.services.doctor import Check

LEADERSHIP_WINDOW = timedelta(seconds=60)
"""A leader writes its heartbeat every 15 seconds; one inside this window is current."""
NO_LEADER = (
    "No controller leader renewed in the last 60 seconds. Check the controller service; "
    "schedules, event starts and automatic restarts wait for it"
)


@dataclass(frozen=True)
class ControllerVersion:
    """A recent heartbeat identity and the automatic starts it allows, without its host or PID."""

    controller_id: int
    version: str
    heartbeat_at: datetime
    allowed_auto_restarts: str


@dataclass(frozen=True)
class About:
    """Installed software and applied schema versions."""

    SCHEMA: ClassVar[str] = "etl-craft/about/1"
    package_version: str
    schema_version: str | None
    server_version: str
    controllers: tuple[ControllerVersion, ...]
    license: str
    docs_url: str


def read_about(ctx: OperationContext, request: NoInput) -> About:
    """Read applied migrations and live controller heartbeat versions in one snapshot."""
    with read_snapshot(ctx.engine) as conn:
        schema = conn.execute(statement(conn, "about_schema")).scalar_one_or_none()
        controllers = tuple(
            ControllerVersion(
                row.controller_id, row.version, as_utc(row.heartbeat_at), row.allowed_auto_restarts
            )
            for row in recent_controllers(conn, datetime.now(UTC))
        )
    package = metadata("etl-craft")
    license_name = package["License-Expression"] or package["License"]
    if not license_name:
        raise MetadataError(
            "package license is missing; expected installed license metadata; reinstall etl-craft"
        )
    release_line = ".".join(__version__.split(".")[:2])
    return About(
        __version__,
        schema,
        __version__,
        controllers,
        license_name,
        f"https://docs.etl-craft.dev/{release_line}/",
    )


def recent_controllers(conn: Connection, now: datetime) -> Sequence[Row[tuple[object, ...]]]:
    """Return the unstopped controllers whose heartbeat falls inside the leadership window."""
    since = now - LEADERSHIP_WINDOW
    return conn.execute(statement(conn, "about_controllers"), {"since": since}).all()


def leadership_checks(engine: Engine) -> list["Check"]:
    """Report whether a controller leader renewed recently; doctor runs it once reachable."""
    from etl_craft.services.doctor import ok, warn

    with engine.connect() as conn:
        rows = recent_controllers(conn, datetime.now(UTC))
    if not rows:
        return [warn("Controller leadership", NO_LEADER)]
    leader = max(rows, key=lambda row: as_utc(row.heartbeat_at))
    return [
        ok(
            "Controller leadership",
            f"controller {leader.controller_id} renewed at "
            f"{as_utc(leader.heartbeat_at):%Y-%m-%d %H:%M:%S} UTC",
        )
    ]
