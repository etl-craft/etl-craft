"""Select the rows that break a business rule in the shape reject tables store."""

from collections.abc import Sequence

from sqlalchemy.engine import Connection
from sqlglot import exp

from etl_craft.core.errors import SqlGuardError
from etl_craft.core.load_rules import ColumnKind, classify_type
from etl_craft.dialects.business_rules import quote_output_key
from etl_craft.dialects.warehouse.base import WarehouseDialect
from etl_craft.dialects.warehouse.rule_flags import key_set

REJECT_AUDIT = (
    "EC_PIPELINE_RUN_ID",
    "EC_PIPELINE_ID",
    "EC_TASK_RUN_ID",
    "EC_CREATED_AT",
    "EC_CREATED_BY",
)
"""Actor and run stamps on the engine's reject ledgers."""
REJECT_COLUMNS = (*REJECT_AUDIT, "EC_REJECT_REASON", "EC_REJECT_COLUMN")
"""Required private columns that distinguish a reject ledger from a business table."""

ENGINE_COLUMNS = frozenset(
    {
        *(name.lower() for name in REJECT_COLUMNS),
        "ec_row_hash",
        "ec_protection",
        "ec_row_fingerprint",
        "ec_protection_request_id",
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


def text_literal(dialect: WarehouseDialect | None, value: str) -> str:
    """Write ``value`` as a literal that SQLAlchemy never reads a bind name in."""
    if dialect is not None and dialect.standard_sql and "\\" in value:
        raise SqlGuardError(
            f"the value {value!r} has a backslash, which some databases read as an escape inside "
            "a text literal; expected none on a generic warehouse; rename the file or key at its "
            "source, or read the value in a Python task, which binds it"
        )
    name = dialect.sqlglot_dialect if dialect is not None else None
    return exp.Literal.string(value).sql(dialect=name).replace(":", r"\:")


def column_texts(
    conn: Connection, dialect: WarehouseDialect, table: str, columns: Sequence[str]
) -> dict[str, str]:
    """Render each quoted column as text; Trino cannot cast nested and binary values to it."""
    if dialect.sqlglot_dialect != "trino":
        return {name: dialect.as_text(name) for name in columns}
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
    if dialect.standard_sql:
        # Bound, because databases disagree on what a backslash in a literal means.
        shown, chosen = ":rule_reason", ", ".join(f":rule_key_{i}" for i in range(len(keys)))
    else:
        shown, chosen = text_literal(dialect, reason), key_set(dialect, keys)
    return (
        f"(SELECT {values}, 'REJECT' AS etl_action, {shown} AS etl_reason, "
        f"{dialect.typed_text('NULL')} AS etl_column FROM {table} t "
        f"WHERE {scope} AND {key} IN ({chosen or 'NULL'})) etl_rule_rows"
    )


def rejected_binds(dialect: WarehouseDialect, reason: str, keys: Sequence[str]) -> dict[str, str]:
    """Return the values ``rejected_rows`` leaves to bind."""
    if not dialect.standard_sql:
        return {}
    return {"rule_reason": reason} | {f"rule_key_{i}": key for i, key in enumerate(keys)}


def count_rejects(rejects: str) -> str:
    """Count one rule's rows of one task run."""
    return (
        f"SELECT COUNT(*) FROM {rejects} WHERE EC_TASK_RUN_ID = :task_run_id "
        "AND EC_REJECT_REASON = :reject_reason"
    )
