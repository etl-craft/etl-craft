"""DDL invalidates task metadata, including statements issued directly by a dialect."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlglot import exp, parse_one
from sqlglot.errors import SqlglotError

from etl_craft.core.enums import TableFormat

if TYPE_CHECKING:
    from etl_craft.dialects.warehouse.base import WarehouseDialect

ColumnMetadata = tuple[str, str, int | None, int | None, str]


@dataclass(frozen=True)
class TableMetadata:
    """Complete column types, with storage evidence available in the same read."""

    columns: tuple[ColumnMetadata, ...]
    table_format: TableFormat | None = None


def not_null_columns(columns: Sequence[ColumnMetadata]) -> set[str]:
    """Return lower-case names of columns declared ``NOT NULL`` in warehouse metadata."""
    return {
        name.lower() for name, _, _, _, nullable in columns if nullable.upper() in {"NO", "FALSE"}
    }


def unbounded_varchar(data_type: str) -> str:
    """Render string types for Iceberg storage that does not retain VARCHAR bounds."""
    return re.sub(r"\bVARCHAR\s*\(\s*\d+\s*\)", "VARCHAR", data_type, flags=re.IGNORECASE)


def declared_type(dialect: WarehouseDialect, kind: str) -> str | None:
    """Return the type this warehouse stores for a declared one, None when it is no SQL type."""
    try:
        parsed = exp.DataType.build(kind, dialect=dialect.sqlglot_dialect)
        # build() ignores whatever follows a type it knows; a cast has to use the whole text.
        cast = parse_one(f"CAST(x AS {kind})", dialect=dialect.sqlglot_dialect)
    except (SqlglotError, ValueError):
        return None
    if parsed.this == exp.DataType.Type.UNKNOWN or not isinstance(cast, exp.Cast):
        return None
    stored = dialect.stored_types.get(kind.strip().upper())
    return stored or parsed.sql(dialect=dialect.sqlglot_dialect)


ICEBERG_INTEGERS = {
    exp.DataType.Type.BIGINT: "NUMBER(19,0)",
    exp.DataType.Type.INT: "NUMBER(10,0)",
}
"""How a Snowflake Iceberg table reports its integers; an ordinary table says NUMBER(38,0)."""


def _type(value: str, dialect: str | None) -> exp.DataType:
    kind = exp.DataType.build(value, dialect=dialect)
    if dialect == "snowflake":
        if kind.this in (
            exp.DataType.Type.INT,
            exp.DataType.Type.BIGINT,
            exp.DataType.Type.SMALLINT,
            exp.DataType.Type.TINYINT,
        ):
            return exp.DataType.build("NUMBER(38,0)", dialect=dialect)
        if kind.this == exp.DataType.Type.DECIMAL and not kind.expressions:
            return exp.DataType.build("NUMBER(38,0)", dialect=dialect)
    if kind.this == exp.DataType.Type.DECIMAL and len(kind.expressions) == 1:
        kind.append("expressions", exp.DataTypeParam(this=exp.Literal.number(0)))
    return exp.DataType.build(kind.sql(dialect=dialect), dialect=dialect)


def same_type(declared: str, deployed: str, dialect: str | None) -> bool:
    """Compare declared and observed SQL types using warehouse aliases and precision."""
    before, after = _type(declared, dialect), _type(deployed, dialect)
    if dialect == "snowflake":
        iceberg = ICEBERG_INTEGERS.get(exp.DataType.build(declared, dialect=dialect).this)
        if iceberg is not None and after == _type(iceberg, dialect):
            return True
    if (
        dialect == "snowflake"
        and before.this == exp.DataType.Type.TIMESTAMP
        and after.this
        in (
            exp.DataType.Type.TIMESTAMPNTZ,
            exp.DataType.Type.TIMESTAMPTZ,
            exp.DataType.Type.TIMESTAMPLTZ,
        )
    ):
        before.set("this", after.this)
    if (
        dialect == "databricks"
        and before.this == exp.DataType.Type.TEXT
        and after.this == exp.DataType.Type.VARCHAR
    ):
        before.set("this", after.this)  # Databricks names a VARCHAR without a length STRING.
    if (
        before.this == after.this
        and not before.expressions
        and before.this
        in (
            exp.DataType.Type.VARCHAR,
            exp.DataType.Type.TEXT,
            exp.DataType.Type.CHAR,
            exp.DataType.Type.TIMESTAMP,
            exp.DataType.Type.TIMESTAMPNTZ,
            exp.DataType.Type.TIMESTAMPTZ,
            exp.DataType.Type.TIMESTAMPLTZ,
        )
    ):
        after.set("expressions", [])
    return before == after


def projection_names(sql: str, dialect: str | None, case: str | None) -> list[str] | None:
    """Return explicit projection identifiers; stars and driver-named expressions need a probe."""
    try:
        root = parse_one(sql, read=dialect)
    except SqlglotError:
        return None
    while isinstance(root, (exp.Union, exp.Intersect, exp.Except, exp.Subquery)):
        root = root.this
    if not isinstance(root, exp.Select):
        return None
    names = []
    fold = {"lower": str.lower, "upper": str.upper}.get(case or "", str)
    for selected in root.expressions:
        identifier = (
            selected.args.get("alias") if isinstance(selected, exp.Alias) else selected.this
        )
        if not isinstance(identifier, exp.Identifier) or selected.is_star or identifier.quoted:
            return None
        names.append(identifier.name if identifier.quoted else fold(identifier.name))
    return names if len({name.lower() for name in names}) == len(names) else None


def ddl_tables(sql: str, dialect: str | None) -> set[str] | None:
    """Return changed table names; unknown DDL invalidates every cached shape."""
    verb = sql.lstrip().split(None, 1)[0].upper() if sql.strip() else ""
    if verb.startswith(("--", "/*")):
        return None
    if verb not in {"CREATE", "ALTER", "DROP", "RENAME", "COMMENT"}:
        return set()
    try:
        root = parse_one(sql, read=dialect)
    except SqlglotError:
        return None
    if not isinstance(root, (exp.Create, exp.Alter, exp.Drop)):
        return None
    if isinstance(root, (exp.Create, exp.Drop)) and root.args.get("kind") == "INDEX":
        return set()
    if not isinstance(root.this, exp.Table):
        return None
    names = {root.this.name.lower()}
    for rename in root.find_all(exp.AlterRename):
        if isinstance(rename.this, exp.Table):
            names.add(rename.this.name.lower())
    return names


def describe_result(
    conn: Connection, sql: str, kind: Callable[[object], str | None]
) -> list[tuple[str, str]] | None:
    """Read exact driver types; unknown types require materialized catalog metadata."""
    with conn.execute(text(sql)) as result:
        columns = result.cursor.description
        types = [kind(column) for column in columns]
        if any(value is None for value in types):
            return None
        return [
            (str(column[0]), value)
            for column, value in zip(columns, types, strict=True)
            if value is not None
        ]


def declarable_source(sql: str, dialect: str | None) -> bool:
    """Protocol types omit collations inherited from source columns or explicit COLLATE."""
    try:
        root = parse_one(sql, read=dialect)
    except SqlglotError:
        return False
    return root.find(exp.Table, exp.Column, exp.Collate) is None
