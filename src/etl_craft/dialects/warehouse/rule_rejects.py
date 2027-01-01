"""Select the rows that break a business rule in the shape reject tables store."""

from collections.abc import Sequence

from sqlalchemy.engine import Connection
from sqlglot import exp

from etl_craft.core.load_rules import ColumnKind, classify_type
from etl_craft.dialects.business_rules import quote_output_key
from etl_craft.dialects.warehouse.base import REJECT_COLUMNS, WarehouseDialect
from etl_craft.dialects.warehouse.rule_flags import key_set

ENGINE_COLUMNS = frozenset(
    {
        *(name.lower() for name in REJECT_COLUMNS),
        "hash_key",
        "etl_protection",
        "etl_row_fingerprint",
        "etl_protection_request_id",
    }
)
"""Columns a copy leaves out: the reject table's own, and the engine's private ones."""


def copied_columns(columns: Sequence[str], dialect: WarehouseDialect) -> list[str]:
    """Quote the checked table's own columns as the warehouse spells them."""
    return [
        quote_output_key(name, dialect.sqlglot_dialect)
        for name in columns
        if name.lower() not in ENGINE_COLUMNS
    ]


def text_literal(dialect: WarehouseDialect, value: str) -> str:
    """Write ``value`` as a literal that SQLAlchemy never reads a bind name in."""
    return exp.Literal.string(value).sql(dialect=dialect.sqlglot_dialect).replace(":", r"\:")


def column_texts(
    conn: Connection, dialect: WarehouseDialect, table: str, columns: Sequence[str]
) -> dict[str, str]:
    """Render each quoted column as text; Trino cannot cast nested and binary values to it."""
    if dialect.sqlglot_dialect != "trino":
        return {name: f"CAST({name} AS {dialect.string_type})" for name in columns}
    types = dialect.full_column_types(conn, table)
    rendered = {}
    for name in columns:
        kind = types[name.strip('"').lower()]
        if classify_type(kind).kind == ColumnKind.BINARY:
            rendered[name] = f"to_hex({name})"
        elif kind.lower().startswith(("array", "map", "row")):
            rendered[name] = f"json_format(CAST({name} AS JSON))"
        else:
            rendered[name] = f"CAST({name} AS VARCHAR)"
    return rendered


def rejected_rows(
    dialect: WarehouseDialect,
    table: str,
    texts: dict[str, str],
    reason: str,
    condition: tuple[str, str, Sequence[str]],
) -> str:
    """Return the relation of ``table``'s rows in scope whose text key is one of the keys."""
    scope, key, keys = condition
    values = ", ".join(f"{value} AS {name}" for name, value in texts.items())
    return (
        f"(SELECT {values}, 'REJECT' AS etl_action, {text_literal(dialect, reason)} AS etl_reason, "
        f"CAST(NULL AS {dialect.string_type}) AS etl_column FROM {table} t "
        f"WHERE {scope} AND {key} IN ({key_set(dialect, keys)})) etl_rule_rows"
    )


def count_rejects(rejects: str) -> str:
    """Count one rule's rows of one task run."""
    return (
        f"SELECT COUNT(*) FROM {rejects} WHERE TASK_RUN_ID = :task_run_id "
        "AND REJECT_REASON = :reject_reason"
    )
