"""Portable idempotent mirror publication using engine-built primary-key predicates."""

from sqlalchemy import text
from sqlalchemy.engine import Connection

from etl_craft.dialects.cloning import key_predicate
from etl_craft.dialects.warehouse.copying import insert_rows, statements


def replace_keys(
    conn: Connection, mirror: str, keys: list[str], removed: list[list[object]]
) -> None:
    """Delete exactly the changed keys before reinsertion, including purge tombstones."""
    where, params = key_predicate(keys, removed)
    conn.execute(text(f"DELETE FROM {mirror} WHERE {where}"), params)


def write_rows(
    conn: Connection,
    mirror: str,
    names: list[str],
    rows: list[tuple[object, ...]],
    bound_values: int,
) -> None:
    """Insert ``rows`` in as few statements as the dialect's bound values allow."""
    for chunk in statements(rows, len(names), bound_values):
        conn.execute(*insert_rows(mirror, names, chunk))
