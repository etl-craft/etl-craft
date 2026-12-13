"""Engine DBs created by etl-craft 0.9.0a1 to 0.9.0a4, whose ledgers name only the baseline.

Those releases recorded ``baseline-0.9.0`` with the checksum of the label itself and changed
``schema.sql`` in place between them, so the ledger cannot say which schema a database has. Each
published state is told apart by the catalog, and the packaged migrations it already contains
are recorded as applied before ``migrate`` applies the rest. A database that matches no
published state is refused before anything changes.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import inspect
from sqlalchemy.engine import Connection

from etl_craft.core.enums import ActionName, ActionOutcome
from etl_craft.core.errors import ExitCode, MigrationError
from etl_craft.engine.audit import ActionRequest
from etl_craft.engine.queries import statement

logger = logging.getLogger(__name__)

ERASURE = "0001_erasure_write_action.sql"
LOOKS = "0002_gate_wait_looks_by_kind.sql"
LOOKS_LIMITED = "looks>=0andlooks<=30"
LOOKS_BY_KIND = "looks>=0andwait_kind<>'dependency'orlooks<=30"


@dataclass(frozen=True)
class Catalog:
    """The catalog facts that differ between published alpha Engine DBs."""

    write_action: bool
    looks: str


@dataclass(frozen=True)
class PublishedState:
    """One published schema and the packaged migrations it already contains."""

    releases: str
    catalog: Catalog
    contains: tuple[str, ...]


PUBLISHED = (
    PublishedState("0.9.0a1", Catalog(False, LOOKS_LIMITED), ()),
    PublishedState("0.9.0a2", Catalog(True, LOOKS_LIMITED), (ERASURE,)),
    PublishedState("0.9.0a3, 0.9.0a4", Catalog(True, LOOKS_BY_KIND), (ERASURE, LOOKS)),
)


def read_catalog(conn: Connection) -> Catalog:
    """Read the facts that tell the published states apart."""
    inspector = inspect(conn)
    tables = {name.upper(): name for name in inspector.get_table_names()}
    columns = (
        {column["name"].upper() for column in inspector.get_columns(tables["AUD_ERASURE_SUBJECTS"])}
        if "AUD_ERASURE_SUBJECTS" in tables
        else set()
    )
    checks = (
        inspector.get_check_constraints(tables["AUD_GATE_WAITS"])
        if "AUD_GATE_WAITS" in tables
        else []
    )
    looks = next(
        (normal(check["sqltext"]) for check in checks if check["name"] == "ck_gate_wait_looks"),
        "(missing)",
    )
    return Catalog("WRITE_ACTION" in columns, looks)


def normal(sql: str) -> str:
    """Compare CHECK text across dialects: no case, whitespace, parentheses or casts."""
    return re.sub(r"::\w+|[\s()]|^check", "", sql.lower())


def recognise(conn: Connection) -> PublishedState:
    """Return the published state this Engine DB is in, or refuse it unchanged."""
    found = read_catalog(conn)
    for state in PUBLISHED:
        if state.catalog == found:
            return state
    raise MigrationError(
        "this Engine DB's ledger names only baseline-0.9.0, so it was created by etl-craft "
        "0.9.0a1 to 0.9.0a4, but its schema matches none of them: found "
        f"AUD_ERASURE_SUBJECTS.WRITE_ACTION {'present' if found.write_action else 'absent'} and "
        f"AUD_GATE_WAITS.ck_gate_wait_looks {found.looks!r}; expected "
        + "; ".join(
            f"{state.releases}: WRITE_ACTION "
            f"{'present' if state.catalog.write_action else 'absent'}, {state.catalog.looks!r}"
            for state in PUBLISHED
        )
        + ". Nothing was changed. Report this as an etl-craft defect, with this message."
    )


def record_contained(conn: Connection, state: PublishedState, checksums: dict[str, str]) -> None:
    """Record the migrations ``state`` already contains, and why, under the acting actor."""
    for version in state.contains:
        conn.execute(
            statement(conn, "record_migration"),
            {"source": "ENGINE", "version": version, "checksum": checksums[version]},
        )
    reason = (
        f"Engine DB created by etl-craft {state.releases}; its schema already contains "
        f"{', '.join(state.contains) or 'no packaged migration'}"
    )
    request = ActionRequest(
        ActionName.MIGRATE,
        {"recognised": state.releases, "recorded": list(state.contains), "reason": reason},
        datetime.now(UTC),
        outcome=ActionOutcome.SUCCESS,
        exit_code=ExitCode.SUCCESS,
    )
    request.write(conn)
    logger.info("recognised %s; recorded as already applied: %s", reason, list(state.contains))
