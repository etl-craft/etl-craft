"""DuckDB warehouse, native tables in one file."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any, ClassVar

from sqlalchemy import text
from sqlalchemy.engine import Connection, CursorResult, Engine
from sqlalchemy.engine.interfaces import DBAPIConnection

from etl_craft.config.auth import warehouse_by_key
from etl_craft.core.enums import FailureClass, TableFormat
from etl_craft.core.failures import Failure
from etl_craft.dialects.failure_evidence import driver_error
from etl_craft.dialects.warehouse.base import ReplaceStrategy, WarehouseDialect
from etl_craft.dialects.warehouse.metadata import declarable_source


class DuckDBWarehouse(WarehouseDialect):
    """DuckDB, native tables in one file.

    Only one process may write a DuckDB file at a time, so warehouse access is queued.
    """

    session_fencing = True
    """Embedded: a statement runs inside its own process, so that process ending stops it."""

    def running_tagged(self, conn: Connection, tag: str) -> int:
        """No other process's statement can be running in an embedded database."""
        return 0

    def script_autocommit(self, engine: Engine, driver: DBAPIConnection) -> None:
        """Keep the native driver's autocommit outside explicit file transactions."""
        return None

    def classify_failure(self, error: BaseException) -> Failure:
        """DuckDB reports SQL and transaction errors as native exception classes."""
        error = driver_error(error)
        failure = super().classify_failure(error)
        names = {base.__name__ for base in type(error).__mro__}
        if names & {
            "TransactionException",
            "IOException",
            "OutOfMemoryException",
            "InterruptException",
        }:
            return replace(failure, kind=FailureClass.TRANSIENT)
        if names & {
            "ParserException",
            "BinderException",
            "CatalogException",
            "PermissionException",
        }:
            return replace(failure, kind=FailureClass.PERMANENT)
        return failure

    metadata_types_complete = True
    dml_rowcounts = True

    def describe_select(self, conn: Connection, sql: str) -> list[tuple[str, str]] | None:
        """DESCRIBE a zero-row SELECT, preserving complete nested and decimal types."""
        if self.spec.table_format == TableFormat.ICEBERG or not declarable_source(
            sql, self.sqlglot_dialect
        ):
            # Iceberg column types come from the materialized stage.
            return None
        rows = conn.execute(text(f"DESCRIBE {self.event_probe_sql(sql, 0)}")).all()
        return [(str(row[0]), str(row[1])) for row in rows]

    def affected_rows(self, result: CursorResult[Any]) -> int:
        """DuckDB returns the exact modified count as its DML result's Count row."""
        return int(result.scalar_one())

    spec = warehouse_by_key("duckdb")
    sqlglot_dialect = "duckdb"
    replace_strategy: ReplaceStrategy = "transactional"
    single_writer = True
    process_local_queries = True

    def timestamp_text(self, value: str, kind: str) -> str:
        """Normalize aware timestamps explicitly, including after a timezone change."""
        utc = (
            f"({value} AT TIME ZONE 'UTC')"
            if "WITH TIME ZONE" in kind or kind == "TIMESTAMPTZ"
            else f"CAST({value} AS TIMESTAMP)"
        )
        return f"STRFTIME({utc}, '%Y-%m-%dT%H:%M:%S.%f')"

    session_sql = "SET TimeZone = 'UTC'"

    def replacement_comment(self, conn: Connection, target: str) -> str | None:
        """Read the native table's comment before replacing its definition."""
        catalog, schema, table = target.split(".")
        value = conn.execute(
            text(
                "SELECT comment FROM duckdb_tables() WHERE database_name = :catalog "
                "AND schema_name = :schema AND table_name = :table"
            ),
            {"catalog": catalog, "schema": schema, "table": table},
        ).scalar_one()
        return None if value is None else str(value)

    stored_types: ClassVar[Mapping[str, str]] = {
        "TIMESTAMP(0)": "TIMESTAMP_S",
        "TIMESTAMP(3)": "TIMESTAMP_MS",
        "TIMESTAMP(6)": "TIMESTAMP",
        "TIMESTAMP(6) WITHOUT TIME ZONE": "TIMESTAMP",
        "TIMESTAMP(9)": "TIMESTAMP_NS",
        "TIMESTAMP(6) WITH TIME ZONE": "TIMESTAMP WITH TIME ZONE",
    }
    """DuckDB refuses a precision on zoned timestamps, which hold microseconds."""

    def live_grants(self, conn: Connection, target: str) -> tuple[str, ...] | None:
        """DuckDB has no table privileges; file access is its boundary."""
        return None

    def live_definition(self, conn: Connection, target: str, kind: str | None) -> str:
        """DuckDB's stored CREATE statement, then the comments it keeps apart from it."""
        catalog, schema, name = target.split(".")
        source = "duckdb_views()" if kind == "VIEW" else "duckdb_tables()"
        name_column = "view_name" if kind == "VIEW" else "table_name"
        where = (
            "lower(database_name) = lower(:catalog) AND lower(schema_name) = lower(:schema) AND "
            "lower({}) = lower(:name)"
        )
        values = {"catalog": catalog, "schema": schema, "name": name}
        found = conn.execute(
            text(f"SELECT sql, comment FROM {source} WHERE {where.format(name_column)}"), values
        ).one()
        statements = [str(found.sql).strip().rstrip(";")]
        keyword = "VIEW" if kind == "VIEW" else "TABLE"
        if found.comment:
            statements.append(f"COMMENT ON {keyword} {target} IS {_literal(found.comment)}")
        statements += [
            f"COMMENT ON COLUMN {target}.{row.column_name} IS {_literal(row.comment)}"
            for row in conn.execute(
                text(
                    "SELECT column_name, comment FROM duckdb_columns() WHERE "
                    f"{where.format('table_name')} AND comment IS NOT NULL ORDER BY column_index"
                ),
                values,
            )
        ]
        return ";\n\n".join(statements) + ";"

    def full_column_types(self, conn: Connection, table: str) -> dict[str, str]:
        """DuckDB's information schema retains precision and complete nested types."""
        query, parameters = self.column_metadata_query(conn, table, "column_name, data_type")
        rows = conn.execute(text(query), parameters).all()
        return {str(row[0]).lower(): str(row[1]) for row in rows}


def _literal(value: object) -> str:
    return "'" + str(value).replace("'", "''") + "'"
