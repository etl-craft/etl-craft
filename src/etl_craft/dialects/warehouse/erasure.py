"""Bound identifier equality and row-level DELETE without exposing parameter values."""

from dataclasses import dataclass

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlglot import Dialect, exp, parse_one
from sqlglot.errors import SqlglotError

from etl_craft.core.enums import TableFormat
from etl_craft.core.erasure import ErasureSelection
from etl_craft.core.errors import HandlerError
from etl_craft.dialects.business_rules import quote_output_key
from etl_craft.dialects.warehouse.base import WarehouseDialect
from etl_craft.dialects.warehouse.generic import GenericWarehouse
from etl_craft.dialects.warehouse.rule_rejects import REJECT_COLUMNS


def columns(warehouse: Engine, dialect: WarehouseDialect, table: str) -> tuple[str, ...]:
    """Read the native physical shape without sampling personal values."""
    try:
        with warehouse.connect() as conn:
            table = dialect.erasure_table(conn, table)
            return tuple(
                str(row[0])
                for row in dialect.read_metadata(
                    conn, dialect.erasure_metadata_table(table)
                ).columns
            )
    except SQLAlchemyError:
        raise HandlerError(
            f"table {table}: metadata read failed; expected an existing readable warehouse "
            "table; correct --table or restore the warehouse connection and retry"
        ) from None


def selection_columns(
    warehouse: Engine, dialect: WarehouseDialect, selection: ErasureSelection
) -> tuple[str, ...]:
    """Require an engine reject ledger before selecting an optional auxiliary."""
    if not selection.optional:
        return selection.columns
    existing = set(columns(warehouse, dialect, selection.entry.table))
    if not existing:
        return ()
    missing = set(REJECT_COLUMNS) - {name.upper() for name in existing}
    if missing:
        raise HandlerError(
            f"{selection.entry.table}: missing {sorted(missing)}; expected the package reject "
            "ledger; restore its audit shape or move the team-owned table out of the reserved "
            "__rejects path before erasing"
        )
    return tuple(column for column in selection.columns if column in existing)


@dataclass(frozen=True)
class ErasureDelete:
    """Resolved SQL and physical columns; the personal key remains a bound parameter."""

    target: str
    native: str
    predicate: str
    types: dict[str, str]

    @property
    def count(self) -> str:
        """Count the exact deletion predicate without materializing personal values."""
        return f"SELECT COUNT(*) FROM {self.target} WHERE {self.predicate}"

    def hashes(self, expression: str) -> str:
        """Project only the typed business-key fingerprint of each affected row."""
        return (
            f"SELECT DISTINCT {expression} AS key_hash FROM {self.target} t WHERE {self.predicate}"
        )

    def fully_selected_hashes(
        self, expression: str, keys: tuple[str, ...], dialect: WarehouseDialect
    ) -> str:
        """Identify business keys whose every physical version is being erased."""
        match = " AND ".join(
            f"other.{quote_output_key(c, dialect.sqlglot_dialect)} IS NOT DISTINCT FROM "
            f"t.{quote_output_key(c, dialect.sqlglot_dialect)}"
            for c in keys
        )
        return (
            self.hashes(expression) + f" AND NOT EXISTS (SELECT 1 FROM {self.target} other "
            f"WHERE {match} AND NOT COALESCE(({self.predicate}),FALSE))"
        )

    def selected_rows(self, keys: tuple[str, ...], *, whole: bool) -> str:
        """Narrow ``t`` to the rows being erased, in standard SQL only.

        ``whole`` keeps the business keys that will have no protected version left.
        """
        if not whole:
            return f" AND {self.predicate}"
        names = [quote_output_key(key, None) for key in keys]
        match = " AND ".join(
            f"(other.{n} = t.{n} OR (other.{n} IS NULL AND t.{n} IS NULL))" for n in names
        )
        return (
            f" AND {self.predicate} AND NOT EXISTS (SELECT 1 FROM {self.target} other "
            f"WHERE {match} AND other.EC_PROTECTION IS NOT NULL "
            f"AND CASE WHEN {self.predicate} THEN 1 ELSE 0 END = 0)"
        )

    def statement(self, keys: tuple[str, ...], dialect: WarehouseDialect, conn: Connection) -> str:
        """One MERGE deletes the selected keys, with PostgreSQL's pre-15 DELETE fallback."""
        from etl_craft.dialects.warehouse.merges import delete_merge

        if not dialect.supports_insert_merge(conn):
            return f"DELETE FROM {self.target} WHERE {self.predicate}"
        quoted = tuple(quote_output_key(c, dialect.sqlglot_dialect) for c in keys)
        source = f"(SELECT DISTINCT {', '.join(quoted)} FROM {self.target} WHERE {self.predicate})"
        return delete_merge(self.target, source, quoted, null_safe=True)


def deletion_plan(
    conn: Connection, dialect: WarehouseDialect, table: str, selected: tuple[str, ...]
) -> ErasureDelete:
    """Resolve a case-aware predicate using only declared types and quoted identifiers."""
    native = dialect.erasure_table(conn, table)
    target = ".".join(
        quote_output_key(p, dialect.sqlglot_dialect) for p in dialect.relation(native).split(".")
    )
    types = dialect.full_column_types(conn, dialect.erasure_metadata_table(native))
    missing = {column.lower() for column in selected} - types.keys()
    if missing:
        raise HandlerError(
            f"{table}: missing type metadata for {sorted(missing)}; "
            "expected complete column types; restore warehouse "
            "metadata and retry erasure"
        )
    if isinstance(dialect, GenericWarehouse):
        matches = [dialect.bound_match(conn, native, c, ":erasure_value") for c in selected]
        return ErasureDelete(target, native, f"({' OR '.join(matches)})", types)
    predicate = " OR ".join(
        f"{quote_output_key(column, dialect.sqlglot_dialect)}=CAST(:erasure_value "
        f"AS {types[column.lower()]})"
        for column in selected
    )
    return ErasureDelete(target, native, f"({predicate})", types)


@dataclass(frozen=True)
class OldVersions:
    """Where a warehouse keeps deleted rows readable, and how their expiry is bounded."""

    kept_in: str
    remedy: str
    warehouse_bound: str | None = None
    """The bound the warehouse always applies, when it has one."""


_ICEBERG = OldVersions(
    "Iceberg snapshots",
    "set SNAPSHOT_RETENTION_DAYS in tables.csv (Trino over Iceberg) or expire snapshots "
    "in the catalog's own maintenance",
)
_DELTA = OldVersions(
    "Delta table history",
    "set delta.deletedFileRetentionDuration on the table and run VACUUM on a schedule",
)
_SNOWFLAKE = OldVersions(
    "Snowflake Time Travel and Fail-safe",
    "lower DATA_RETENTION_TIME_IN_DAYS on the table",
    "DATA_RETENTION_TIME_IN_DAYS (at most 90 days) plus 7 days of Fail-safe",
)


def old_versions(dialect: WarehouseDialect, table_format: TableFormat) -> OldVersions | None:
    """Name the time-travel store that still holds erased rows, or ``None`` when none does."""
    if dialect.spec.key.startswith("databricks"):
        return _DELTA
    if dialect.spec.key.startswith("snowflake"):
        return _SNOWFLAKE
    return _ICEBERG if table_format == TableFormat.ICEBERG else None


def column_identity(value: str, dialect: WarehouseDialect) -> str:
    """Accept exactly one SQL identifier and use native identifier normalization."""
    try:
        column = parse_one(value, read=dialect.sqlglot_dialect, into=exp.Identifier)
        if not isinstance(column, exp.Identifier) or column.comments:
            raise HandlerError("erasure column: expected one identifier; correct --column")
        return Dialect.get_or_raise(dialect.sqlglot_dialect).normalize_identifier(column).name
    except SqlglotError:
        raise HandlerError(
            f"column {value!r}: expected one SQL identifier; correct --column"
        ) from None


def resolved_column(
    warehouse: Engine, dialect: WarehouseDialect, table: str, column: str, *, lineage: bool = False
) -> str:
    """Resolve physical labels, refusing ambiguous case-folded lineage rather than guessing."""
    language = Dialect.get_or_raise(dialect.sqlglot_dialect)
    found = columns(warehouse, dialect, table)
    matches = [
        name
        for name in found
        if (
            name.lower() == column.lower()
            if lineage or dialect.standard_sql
            else language.normalize_identifier(exp.to_identifier(name, quoted=True)).name == column
        )
    ]
    if len(matches) != 1:
        raise HandlerError(
            f"{table}.{column}: found {len(matches)} matching columns; expected one existing, "
            "unambiguous warehouse column; correct --table/--column, create the table, or "
            "give case-distinct columns unique aliases before erasing"
        )
    return matches[0]
