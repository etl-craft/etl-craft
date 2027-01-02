"""Trino warehouse over an Iceberg catalog."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any, ClassVar

from sqlalchemy import TextClause, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.config.auth import warehouse_by_key
from etl_craft.core.enums import AuthMode, FailureClass, IcebergMaintenance
from etl_craft.core.errors import HandlerError, SqlGuardError
from etl_craft.core.failures import Failure
from etl_craft.core.redaction import mask_text
from etl_craft.dialects.failure_evidence import driver_error
from etl_craft.dialects.warehouse.base import (
    Presented,
    ReplaceStrategy,
    WarehouseDialect,
)
from etl_craft.dialects.warehouse.metadata import unbounded_varchar
from etl_craft.dialects.warehouse.replacement import replacement_ddl

if TYPE_CHECKING:
    from etl_craft.config import CloningConfig, ConnectionProfile
    from etl_craft.config.targets import WarehouseUrl


class TrinoIcebergWarehouse(WarehouseDialect):
    """Trino, Iceberg catalog: no temporary tables, no alias on UPDATE or DELETE targets."""

    session_fencing = True
    timestamp_default_precision = 3
    stored_types: ClassVar[Mapping[str, str]] = {
        "TIMESTAMP": "TIMESTAMP(6)",
        "TIMESTAMP WITH TIME ZONE": "TIMESTAMP(6) WITH TIME ZONE",
    }
    """Trino reads a timestamp without a precision as milliseconds; Iceberg stores microseconds."""
    # The Trino client sends values inside EXECUTE IMMEDIATE text, and Iceberg commits each
    # statement as a snapshot: few, large statements, bounded by copying.STATEMENT_BYTES.
    bound_values = 20_000

    def confirm_empty_metadata(self, conn: Connection, table: str) -> None:
        """Trino may omit unreadable Iceberg tables from information_schema."""
        try:
            conn.execute(text(f"SELECT * FROM {table} LIMIT 0")).close()
        except SQLAlchemyError as error:
            cause = driver_error(error)
            if getattr(cause, "error_name", None) == "TABLE_NOT_FOUND":
                return
            failure = HandlerError(
                f"{table}: the catalog or warehouse could not be read: {mask_text(str(cause))}; "
                "check it, then recover the run"
            )
            failure.failure_evidence = self.classify_failure(error)
            raise failure from (error if mask_text(str(error)) == str(error) else None)
        raise HandlerError(
            f"{table}: the table responds but its column metadata is empty; "
            "check the catalog, then recover the run"
        )

    def audit_column_type(self, column: str) -> str:
        """Declare microsecond audit instants explicitly for Iceberg."""
        if column in {"EC_CREATED_AT", "EC_UPDATED_AT"}:
            return "TIMESTAMP(6) WITH TIME ZONE"
        return super().audit_column_type(column)

    def retention_maintenance(
        self, table: str, action: IcebergMaintenance, days: int
    ) -> TextClause | None:
        """Keep the catalog's own retention floor in force for file maintenance."""
        return text(f"ALTER TABLE {table} EXECUTE {action}(retention_threshold => '{days}d')")

    def mirror_table_ddl(self, name: str, column_ddl: str, cloning: CloningConfig) -> str | None:
        """Keep ten metadata files; each commit writes one that lists every snapshot."""
        return (
            f"CREATE TABLE {name} ({column_ddl}) "
            "WITH (delete_after_commit_enabled = true, max_previous_versions = 10)"
        )

    def archive_type_matches(self, actual: str, expected: str) -> bool:
        """Iceberg reports microsecond precision explicitly for archive timestamps."""
        if expected.upper() == "TIMESTAMP WITH TIME ZONE":
            expected = "TIMESTAMP(6) WITH TIME ZONE"
        return self.same_column_type(actual, expected)

    def session_tag_args(self, tag: str) -> Mapping[str, Any]:
        """Label every query of the session through the client's source."""
        return {"source": tag}

    def stop_tagged(self, conn: Connection, tag: str) -> int:
        """Kill each unfinished query whose source is ``tag``."""
        rows = conn.execute(
            text(
                "SELECT query_id AS query_id FROM system.runtime.queries "
                "WHERE source = :tag AND state NOT IN ('FINISHED', 'FAILED')"
            ),
            {"tag": tag},
        ).all()
        for row in rows:
            if not re.fullmatch(r"[0-9a-z_]+", row.query_id):
                raise SqlGuardError(f"Trino returned an unexpected query id {row.query_id!r}")
            try:
                conn.execute(
                    text(
                        f"CALL system.runtime.kill_query(query_id => '{row.query_id}', "
                        "message => 'etl-craft: the lock passed to a new holder')"
                    )
                )
            except SQLAlchemyError as error:
                failure = driver_error(error)
                if not (
                    getattr(failure, "error_name", None) == "NOT_SUPPORTED"
                    and getattr(failure, "message", None)
                    == f"Target query is not running: {row.query_id}"
                ):
                    raise
                # The common fence still proves that no tagged statement remains running.
        return len(rows)

    def running_tagged(self, conn: Connection, tag: str) -> int:
        """Count unfinished queries; a state this code does not know counts as running."""
        return int(
            conn.execute(
                text(
                    "SELECT count(*) AS running FROM system.runtime.queries "
                    "WHERE source = :tag AND state NOT IN ('FINISHED', 'FAILED')"
                ),
                {"tag": tag},
            ).scalar_one()
        )

    def classify_failure(self, error: BaseException) -> Failure:
        """Keep Trino's user errors distinct from resource, external and internal errors."""
        error = driver_error(error)
        failure = super().classify_failure(error)
        if type(error).__name__ == "TrinoAuthError":
            return replace(failure, kind=FailureClass.PERMANENT)
        if type(error).__name__ in {"Http502Error", "Http503Error", "Http504Error"}:
            return replace(failure, kind=FailureClass.TRANSIENT)
        # The coordinator abandoned the query after its client stopped polling for a while.
        if type(error).__name__ == "HttpError" and "Query not found" in str(error):
            return replace(failure, kind=FailureClass.TRANSIENT)
        if getattr(error, "error_name", None) in {
            "EXCEEDED_TIME_LIMIT",
            "SERVER_STARTING_UP",
            "SERVER_SHUTTING_DOWN",
        }:
            return replace(failure, kind=FailureClass.TRANSIENT)
        kind = {
            "USER_ERROR": FailureClass.PERMANENT,
            "EXTERNAL": FailureClass.TRANSIENT,
            "INSUFFICIENT_RESOURCES": FailureClass.TRANSIENT,
            "INTERNAL_ERROR": FailureClass.UNKNOWN,
        }.get(str(getattr(error, "error_type", "")), failure.kind)
        return replace(failure, kind=kind)

    metadata_types_complete = True

    spec = warehouse_by_key("trino_iceberg")
    dml_rowcounts = True
    sqlglot_dialect = "trino"
    catalog_connector_sql = (
        "SELECT connector_name AS connector_name FROM system.metadata.catalogs "
        "WHERE catalog_name = :name"
    )
    replace_strategy: ReplaceStrategy = "create_or_replace"
    overwrite_uses_ctas = True
    hash_metadata_columns = (
        "column_name, data_type, NULL AS numeric_precision, NULL AS numeric_scale"
    )
    identifier_case = "lower"
    storage_parameters = frozenset({"EXTERNAL_LOCATION"})
    update_uses_merge = True
    temporary_tables = False
    mutation_alias = False
    qualified_rename = True
    enforces_primary_keys = False
    bearer_needs_user = False

    def present(self, profile: ConnectionProfile, secret: str, url: WarehouseUrl) -> Presented:
        """Hand the credential to the Trino client through the URL query it reads."""
        user = profile.user or None
        mode = profile.auth_mode
        if mode == AuthMode.TOKEN:
            return Presented(username=user, query={"access_token": secret})
        if mode == AuthMode.OAUTH:
            token = self.oauth_token(profile, secret, url)
            return Presented(username=user, query={"access_token": token})
        if mode == AuthMode.SSO:
            return Presented(username=user, query={"externalAuthentication": "true"})
        if mode == AuthMode.KEY_FILE:
            return Presented(
                username=user,
                query={
                    "cert": str(profile.extra["cert_file"]),
                    "key": str(profile.extra["key_file"]),
                },
            )
        return super().present(profile, secret, url)

    def create_table_as(
        self, conn: Connection, qualified_name: str, select_sql: str, params: Mapping[str, str]
    ) -> None:
        """Run CREATE TABLE ... AS SELECT; ``EXTERNAL_LOCATION`` is the Iceberg table's location.

        Without it, the catalog places the table under its schema's location.
        """
        conn.execute(text(f"CREATE TABLE {qualified_name}{self._location(params)} AS {select_sql}"))

    def declared_table_ddl(self, target: str, columns: str, params: Mapping[str, str]) -> str:
        """Declare an Iceberg table, at ``EXTERNAL_LOCATION`` when one is set."""
        return f"CREATE TABLE {target} ({columns}){self._location(params)}"

    def _location(self, params: Mapping[str, str]) -> str:
        problem = self.task_storage_problem(params)
        if problem:
            raise SqlGuardError(problem)
        location = (params.get("EXTERNAL_LOCATION") or "").strip()
        return f" WITH (location = '{location}')" if location else ""

    def task_storage_problem(self, params: Mapping[str, str]) -> str | None:
        """Refuse an ``EXTERNAL_LOCATION`` containing a quote; it is written into the DDL."""
        location = params.get("EXTERNAL_LOCATION") or ""
        if "'" in location:
            return f"EXTERNAL_LOCATION must not contain a quote: {location!r}"
        return None

    def hash_expression(self, values: list[str], types: list[str] | None = None) -> str:
        """Hex-encode md5(), which takes and returns varbinary on Trino."""
        return f"lower(to_hex(md5(to_utf8({self._hash_input(values, types)}))))"

    def timestamp_text(self, value: str, kind: str) -> str:
        """Keep microseconds without the millisecond truncation of date_format."""
        utc = f"({value} AT TIME ZONE 'UTC')" if "WITH TIME ZONE" in kind else value
        rendered = f"CAST({utc} AS VARCHAR)"
        fraction = f"COALESCE(REGEXP_EXTRACT({rendered}, '[.]([0-9]+)', 1), '')"
        return (
            f"REPLACE(SUBSTR({rendered}, 1, 19), ' ', 'T') || '.' || "
            f"RPAD(SUBSTR({fraction}, 1, 6), 6, '0')"
        )

    session_connect_args: ClassVar[Mapping[str, Any]] = {"timezone": "UTC"}

    def replacement_ddl(
        self,
        conn: Connection,
        target: str,
        select_sql: str,
        params: Mapping[str, str],
        *,
        existing: bool,
    ) -> str:
        """Preserve the existing table's declared properties in one CTAS replacement."""
        if existing:
            if params.get("EXTERNAL_LOCATION"):
                raise SqlGuardError(
                    f"{target}: replacement cannot change EXTERNAL_LOCATION; use OVERWRITE_TABLE"
                )
            ddl = str(conn.execute(text(f"SHOW CREATE TABLE {target}")).scalar_one())
            return replacement_ddl(ddl, target, select_sql, "trino")
        location = (params.get("EXTERNAL_LOCATION") or "").strip()
        clause = f" WITH (location = '{location}')" if location else ""
        return f"CREATE OR REPLACE TABLE {target}{clause} AS {select_sql}"

    def column_comments(self, conn: Connection, target: str) -> dict[str, str]:
        """DESCRIBE carries each column's comment, which information_schema leaves out."""
        rows = conn.execute(text(f"DESCRIBE {target}")).all()
        return {str(row[0]).lower(): str(row[3]) for row in rows if len(row) > 3 and row[3]}

    def table_comment(self, conn: Connection, target: str) -> str | None:
        """Trino lists table comments in system.metadata, not information_schema."""
        catalog, schema, name = target.split(".")
        value = conn.execute(
            text(
                "SELECT comment FROM system.metadata.table_comments WHERE catalog_name = :c "
                "AND schema_name = :s AND table_name = :t"
            ),
            {"c": catalog.lower(), "s": schema.lower(), "t": name.lower()},
        ).scalar_one_or_none()
        return None if value is None else str(value)

    def full_column_types(self, conn: Connection, table: str) -> dict[str, str]:
        """DESCRIBE retains precision and nested types exposed by the Iceberg connector."""
        rows = conn.execute(text(f"DESCRIBE {table}")).all()
        return {str(row[0]).lower(): str(row[1]) for row in rows}

    def evolution_column_type(self, data_type: str) -> str:
        """Iceberg strings have no bounds: a declared VARCHAR(n) is stored as VARCHAR."""
        return unbounded_varchar(data_type)

    def audit_column_contract(self, column: str) -> str:
        """Iceberg reports engine strings without their DDL's ignored length bounds."""
        return unbounded_varchar(super().audit_column_contract(column))
