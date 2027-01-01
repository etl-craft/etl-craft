"""Insert Python rows into a typed table and, when the database refuses one, say which value."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError

from etl_craft.core.enums import FailureClass
from etl_craft.core.redaction import mask_text
from etl_craft.dialects.failure_evidence import driver_error
from etl_craft.dialects.warehouse.base import WarehouseDialect

Row = Sequence[object]

BATCH_VALUES = 10_000
"""Values sent together: each row is its own statement, so this only bounds memory."""


@dataclass(frozen=True)
class RefusedValue:
    """The first row the database refused, by position, and the column at fault if one alone is."""

    row: int
    column: str | None
    value: object
    detail: str


def insert_rows(
    conn: Connection, dialect: WarehouseDialect, table: str, names: Sequence[str], rows: list[Row]
) -> RefusedValue | None:
    """Insert and commit ``rows``, or undo them and return the value the database refused.

    A failure that is not about a value, such as a lost connection, is raised as it is.
    """
    if not rows:
        return None
    try:
        _insert(conn, table, names, rows)
        conn.commit()
    except DBAPIError as error:
        conn.rollback()
        if dialect.classify_failure(error).kind == FailureClass.TRANSIENT:
            raise
        refused = _locate(conn, table, names, rows)
        if refused is None:
            raise
        return refused
    return None


def _insert(conn: Connection, table: str, names: Sequence[str], rows: Sequence[Row]) -> None:
    columns, binds = ", ".join(names), ", ".join(f":v{i}" for i in range(len(names)))
    conn.execute(
        text(f"INSERT INTO {table} ({columns}) VALUES ({binds})"),
        [{f"v{i}": value for i, value in enumerate(row)} for row in rows],
    )


def _locate(
    conn: Connection, table: str, names: Sequence[str], rows: list[Row]
) -> RefusedValue | None:
    """Insert the rows one by one, then the refused row's values one by one; keep none."""
    for index, row in enumerate(rows):
        whole = _refusal(conn, table, names, row)
        if whole is None:
            continue
        for name, value in zip(names, row, strict=True):
            if value is not None and (detail := _refusal(conn, table, [name], [value])):
                return RefusedValue(index, name, value, detail)
        return RefusedValue(index, None, None, whole)
    return None


def _refusal(conn: Connection, table: str, names: Sequence[str], row: Row) -> str | None:
    try:
        _insert(conn, table, names, [row])
    except DBAPIError as error:
        cause = driver_error(error)
        return (mask_text(str(cause)).strip() or type(cause).__name__).splitlines()[0]
    finally:
        conn.rollback()
    return None
