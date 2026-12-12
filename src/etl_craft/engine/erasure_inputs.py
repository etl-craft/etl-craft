"""Private standing erasure inputs, scoped to one project and target."""

from sqlalchemy.engine import Connection

from etl_craft.core.enums_privacy import ErasureAction
from etl_craft.core.erasure import ErasureEntry, ErasureFilter
from etl_craft.engine.queries import statement


def target_entries(conn: Connection, table: str) -> tuple[ErasureEntry, ...]:
    """Read only active entries on the registered physical target."""
    return tuple(
        ErasureEntry(
            table, row.column_name, row.subject_key, row.key_hmac, ErasureAction(row.action)
        )
        for row in conn.execute(statement(conn, "erasure_target_entries"), {"table_name": table})
    )


def locked_inputs(conn: Connection, table: str) -> tuple[ErasureFilter, ...]:
    """Group the statement's protected bindings by column and registration action."""
    groups: dict[tuple[str, ErasureAction], list[str]] = {}
    for entry in target_entries(conn, table):
        groups.setdefault((entry.column, entry.action), []).append(entry.value)
    return tuple(
        ErasureFilter(column, tuple(keys), action) for (column, action), keys in groups.items()
    )
