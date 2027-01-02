"""Replace a reference table from its seed files on a generic warehouse."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from etl_craft.core.enums import SqlAction
from etl_craft.core.errors import SqlGuardError
from etl_craft.core.faults import fault_point
from etl_craft.handlers.sql.session import ROW_ID_COLUMN, Session
from etl_craft.handlers.sql.tables import (
    AUDIT_COLUMNS,
    check_column_names,
    create_declared_target,
    declared_columns,
)
from etl_craft.warehouse.screening import plain_utc


def publish_seed(
    session: Session,
    columns: tuple[tuple[str, str], ...],
    stage: str,
    rows: int,
    writer: SqlAction,
    actor: str,
) -> None:
    """Replace the table's rows with the stage's, in one transaction.

    ``writer`` is the action whose audit columns the table has. A table of another shape is
    dropped and created first, which many databases commit; the next deploy repeats the load
    when this one dies in between.
    """
    check_column_names(session, [name for name, _ in columns])
    declared = declared_columns(session, columns, AUDIT_COLUMNS[writer])
    managed = [*(name for name in declared if name not in dict(columns)), ROW_ID_COLUMN]
    if session.target_relation_type() == "VIEW":
        raise SqlGuardError(
            f"{session.target}: a view of that name exists; expected a table or nothing; drop "
            "the view or rename the seed folder"
        )
    present = {name.lower(): kind for name, kind in session.target_columns()}
    if present and not _same_shape(session, stage, present, managed):
        session.run(f"DROP TABLE {session.relation}", step="drop the table of another shape")
        present = {}
    if not present:
        create_declared_target(session, list(columns), AUDIT_COLUMNS[writer])
        session.conn.commit()
    base = session.row_id_base(rows)
    values = {
        "EC_CREATED_AT": ":now",
        "EC_UPDATED_AT": ":now",
        "EC_CREATED_BY": ":actor",
        "EC_UPDATED_BY": ":actor",
        "EC_ACTIVE_FLAG": "'Y'",
        "EC_DELETE_FLAG": "'N'",
        # Seeds number from below zero, and some databases' ROW_NUMBER is unsigned.
        "EC_ROW_ID": f"{base} + CAST(ROW_NUMBER() OVER () AS DECIMAL(19, 0))",
    }
    written = [name for name in managed if name in values]
    names = [name for name, _ in columns]
    session.run(f"DELETE FROM {session.relation}", step="empty the seed table")
    fault_point("sql.replace.after_clear")
    session.run(
        f"INSERT INTO {session.relation} ({', '.join((*names, *written))}) "
        f"SELECT {', '.join((*names, *(values[name] for name in written)))} FROM {stage}",
        {"now": plain_utc(datetime.now(UTC)), "actor": actor},
        step="insert the seed rows",
    )


def _same_shape(
    session: Session, stage: str, present: dict[str, str], managed: Sequence[str]
) -> bool:
    """Whether the table has the stage's columns, of the same types, and the managed ones."""
    wanted = {name.lower(): kind for name, kind in session.columns(stage)}
    return present.keys() == wanted.keys() | {name.lower() for name in managed} and all(
        present[name] == kind for name, kind in wanted.items()
    )
