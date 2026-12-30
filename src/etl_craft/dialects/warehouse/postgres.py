"""PostgreSQL warehouse, native tables."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.config.auth import warehouse_by_key
from etl_craft.core.errors import SqlGuardError
from etl_craft.core.failures import Failure
from etl_craft.dialects.business_rules import quote_output_key
from etl_craft.dialects.engine.postgres import DEFAULT_PORT, KEEPALIVES, psycopg_auth_kwargs
from etl_craft.dialects.warehouse.base import Presented, ReplaceStrategy, WarehouseDialect
from etl_craft.dialects.warehouse.metadata import declarable_source, describe_result

if TYPE_CHECKING:
    from etl_craft.config import ConnectionProfile
    from etl_craft.config.targets import WarehouseUrl


class PostgresWarehouse(WarehouseDialect):
    """PostgreSQL, native tables."""

    session_fencing = True
    stop_ends_sessions = True

    def session_tag_args(self, tag: str) -> Mapping[str, Any]:
        """Label the session through libpq's application_name, which caps it at 63 bytes."""
        if len(tag.encode()) > 63:
            raise SqlGuardError(f"session tag {tag!r} exceeds PostgreSQL's 63-byte limit")
        return {"application_name": tag}

    def stop_tagged(self, conn: Connection, tag: str) -> int:
        """Terminate every other backend labelled ``tag``, ending its open statement."""
        rows = conn.execute(
            text(
                "SELECT state = 'active' AS was_running, "
                "pg_terminate_backend(pid) AS stopped FROM pg_stat_activity "
                "WHERE application_name = :tag AND pid <> pg_backend_pid()"
            ),
            {"tag": tag},
        ).all()
        return sum(bool(row.was_running) for row in rows)

    def running_tagged(self, conn: Connection, tag: str) -> int:
        """Count the backends still labelled ``tag``, idle or not."""
        return int(
            conn.execute(
                text(
                    "SELECT count(*) AS running FROM pg_stat_activity "
                    "WHERE application_name = :tag AND pid <> pg_backend_pid()"
                ),
                {"tag": tag},
            ).scalar_one()
        )

    def classify_failure(self, error: BaseException) -> Failure:
        """PostgreSQL supplies DB-API classes and SQLSTATE, including lock timeouts."""
        return super().classify_failure(error)

    spec = warehouse_by_key("postgres")
    dml_rowcounts = True
    metadata_types_complete = True
    sqlglot_dialect = "postgres"
    secure_view = "security_barrier"
    replace_strategy: ReplaceStrategy = "transactional"
    identifier_case = "lower"

    def archive_type_matches(self, actual: str, expected: str) -> bool:
        """PostgreSQL reports VARCHAR and timestamps through their SQL-standard spellings."""
        aliases = {
            "CHARACTER VARYING": "VARCHAR",
            "TIMESTAMP WITH TIME ZONE": "TIMESTAMPTZ",
            "TIMESTAMP(6) WITH TIME ZONE": "TIMESTAMPTZ",
            "TIMESTAMP(6) WITHOUT TIME ZONE": "TIMESTAMP",
        }
        actual = aliases.get(actual.upper(), actual.upper())
        expected = aliases.get(expected.upper(), expected.upper())
        return self.same_column_type(actual, expected)

    def describe_select(self, conn: Connection, sql: str) -> list[tuple[str, str]] | None:
        """Use protocol sizes for scalar types; extensions and nested types need the catalog."""
        if not declarable_source(sql, self.sqlglot_dialect):
            return None
        return describe_result(
            conn, self.event_probe_sql(sql, 0), lambda column: self.result_type(conn, column)
        )

    def result_type(self, conn: Connection, column: object) -> str | None:
        """Resolve the driver's OID registry without an extra catalog query."""
        driver = conn.connection.dbapi_connection
        if driver is None:
            return None
        adapters = driver.adapters
        info = adapters.types.get(getattr(column, "type_code", None))
        if info is None or getattr(column, "type_code", None) == getattr(info, "array_oid", None):
            return None
        name = str(info.name)
        if name in {"varchar", "bpchar"}:
            size = getattr(column, "display_size", None)
            return (
                (f"{name}({size})" if size is not None else "VARCHAR")
                if name == "varchar"
                else (f"CHAR({size})" if size is not None else None)
            )
        if name == "numeric":
            precision, scale = getattr(column, "precision", None), getattr(column, "scale", None)
            return (
                f"NUMERIC({precision},{scale})"
                if precision is not None and scale is not None
                else None
            )
        return {
            "int2": "SMALLINT",
            "int4": "INTEGER",
            "int8": "BIGINT",
            "float4": "REAL",
            "float8": "DOUBLE PRECISION",
            "text": "TEXT",
            "bool": "BOOLEAN",
            "bytea": "BYTEA",
            "date": "DATE",
            "uuid": "UUID",
        }.get(name)

    def supports_insert_merge(self, conn: Connection) -> bool:
        """PostgreSQL added MERGE in version 15."""
        return (conn.dialect.server_version_info or (0,)) >= (15,)

    def protection_lock_sql(self, target: str) -> str:
        """Block outside row/schema changes until data and evidence commit."""
        return f"LOCK TABLE {target} IN SHARE ROW EXCLUSIVE MODE"

    def present(self, profile: ConnectionProfile, secret: str, url: WarehouseUrl) -> Presented:
        """Authenticate through psycopg's own arguments, exactly as the Engine DB does.

        A setting the URL's query already names (sslmode, a keepalive) is left to the URL.
        """
        kwargs = psycopg_auth_kwargs(
            profile.auth_mode,
            user=profile.user,
            secret=secret,
            extra=profile.extra,
            host=str(url.host),
            port=int(url.port or DEFAULT_PORT),
        )
        kwargs = {**KEEPALIVES, **kwargs}
        connect_args = {name: value for name, value in kwargs.items() if name not in url.query}
        return Presented(username=profile.user or None, connect_args=connect_args)

    def timestamp_text(self, value: str, kind: str) -> str:
        """Normalize instants to UTC; naive timestamps already represent UTC."""
        utc = (
            f"({value} AT TIME ZONE 'UTC')"
            if "WITH TIME ZONE" in kind or kind == "TIMESTAMPTZ"
            else value
        )
        return f"TO_CHAR({utc}, 'YYYY-MM-DD\"T\"HH24:MI:SS.US')"

    safe_cast = "pg_input_is_valid"

    def input_validity_function(self, conn: Connection | None = None) -> str:
        """Use pg_input_is_valid from PostgreSQL 16 on; pg_temp.etl_input_is_valid before 16."""
        version = (conn.dialect.server_version_info or (0,)) if conn is not None else (16,)
        return "pg_input_is_valid" if version >= (16,) else "pg_temp.etl_input_is_valid"

    def prepare_screening(self, conn: Connection, sql: str) -> None:
        """Create the session input-validity function only when pre-16 screening SQL calls it."""
        if "pg_temp.etl_input_is_valid(" not in sql:
            return
        try:
            conn.execute(text(_ETL_INPUT_IS_VALID_DDL))
        except SQLAlchemyError as error:
            if self.classify_failure(error).code == "42501":
                db = conn.engine.url.database or "database"
                role = conn.engine.url.username or "current_user"
                raise SqlGuardError(
                    f"PostgreSQL database {db!r}: role {role!r} lacks the TEMPORARY privilege "
                    "required to create pg_temp.etl_input_is_valid on PostgreSQL before 16; "
                    f"expected TEMPORARY privilege on database {db!r}; run "
                    f'`GRANT TEMPORARY ON DATABASE "{db}" TO "{role}";`'
                ) from error
            raise

    def reject_checks(self, value: str, kind: str) -> list[tuple[str, str]]:
        """Ask the type's own input function, which refuses an over-long text as well."""
        literal = kind.replace("'", "''")
        return [
            (
                f"NOT pg_input_is_valid(CAST({value} AS TEXT), '{literal}')",
                f"does not cast to {kind}",
            )
        ]

    def date_text(self, value: str) -> str:
        """Use ISO dates even when DateStyle differs."""
        return f"TO_CHAR({value}, 'YYYY-MM-DD')"

    session_sql = "SET TimeZone = 'UTC'"

    def on_connect(self, dbapi_connection: Any, profile: ConnectionProfile, secret: str) -> None:
        """Pin UTC and commit the setting before PostgreSQL's first task transaction."""
        super().on_connect(dbapi_connection, profile, secret)
        dbapi_connection.commit()

    def prepare_update_stage(self, stage: str, keys: tuple[str, ...]) -> tuple[str, ...]:
        """Give the planner merge-key access and current temporary-stage statistics."""
        return (f"CREATE INDEX ON {stage} ({', '.join(keys)})", f"ANALYZE {stage}")

    def live_definition(self, conn: Connection, target: str, kind: str | None) -> str:
        """Rebuild the live relation's DDL from the system catalog; PostgreSQL stores none."""
        catalog, schema, name = target.split(".")
        found = conn.execute(
            text(
                "SELECT c.oid AS oid, c.relkind AS relkind, "
                "quote_ident(n.nspname) || '.' || quote_ident(c.relname) AS qualified "
                "FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE lower(n.nspname)=lower(:schema) AND lower(c.relname)=lower(:name) "
                "AND lower(:catalog)=lower(current_database())"
            ),
            {"catalog": catalog, "schema": schema, "name": name},
        ).one()
        oid, qualified = found.oid, found.qualified
        view = {"v": "VIEW", "m": "MATERIALIZED VIEW"}.get(found.relkind)
        statements = (
            [f"CREATE {view} {qualified} AS\n{_view_query(conn, oid)}"]
            if view
            else [_create_table(conn, oid, qualified, partitioned=found.relkind == "p")]
        )
        statements += [
            str(row[0])
            for row in conn.execute(
                text(
                    "SELECT pg_get_indexdef(i.indexrelid) FROM pg_index i WHERE i.indrelid=:oid "
                    "AND NOT EXISTS (SELECT 1 FROM pg_constraint k WHERE k.conindid=i.indexrelid) "
                    "ORDER BY i.indexrelid"
                ),
                {"oid": oid},
            )
        ]
        statements += [
            f"COMMENT ON {target_kind} IS {literal}"
            for target_kind, literal in conn.execute(
                text(
                    "SELECT CASE WHEN d.objsubid=0 THEN CAST(:kind AS text) || ' ' || :qualified "
                    "ELSE 'COLUMN ' || CAST(:qualified AS text) || '.' || quote_ident(a.attname) "
                    "END, "
                    "quote_literal(d.description) FROM pg_description d "
                    "LEFT JOIN pg_attribute a ON a.attrelid=d.objoid AND a.attnum=d.objsubid "
                    "WHERE d.objoid=:oid AND d.classoid='pg_class'::regclass ORDER BY d.objsubid"
                ),
                {"oid": oid, "qualified": qualified, "kind": view or "TABLE"},
            )
        ]
        return ";\n\n".join(statements) + ";"

    def grant_statement(self, privilege: str, target: str, grantee: str) -> str:
        """Quote a role name that is not a plain lower-case identifier; PUBLIC stays bare."""
        plain = grantee == "PUBLIC" or (grantee.isidentifier() and grantee == grantee.lower())
        role = grantee if plain else '"' + grantee.replace('"', '""') + '"'
        return f"GRANT {privilege} ON TABLE {target} TO {role};"

    def table_comment(self, conn: Connection, target: str) -> str | None:
        """PostgreSQL keeps table comments in pg_description, outside information_schema."""
        name = ".".join(target.split(".")[-2:])
        value = _scalar(conn, "obj_description(to_regclass(:oid), 'pg_class')", name)
        return None if value is None else str(value)

    def column_comments(self, conn: Connection, target: str) -> dict[str, str]:
        """PostgreSQL keeps column comments in pg_description, outside information_schema."""
        rows = conn.execute(
            text(
                "SELECT a.attname, col_description(a.attrelid, a.attnum) FROM pg_attribute a "
                "WHERE a.attrelid=to_regclass(:name) AND a.attnum>0 AND NOT a.attisdropped "
                "AND col_description(a.attrelid, a.attnum) IS NOT NULL"
            ),
            {"name": ".".join(target.split(".")[-2:])},
        )
        return {str(row[0]).lower(): str(row[1]) for row in rows}

    def replacement_comment(self, conn: Connection, target: str) -> str | None:
        """Preserve comments and refuse rebuilding a partitioned parent as an ordinary table."""
        name = ".".join(target.split(".")[-2:])
        row = conn.execute(
            text(
                "SELECT relkind, obj_description(oid) AS comment FROM pg_class "
                "WHERE oid = CAST(:name AS regclass)"
            ),
            {"name": name},
        ).one()
        if row[0] == "p":
            raise SqlGuardError(f"{target}: CTAS cannot preserve partitioning; use OVERWRITE_TABLE")
        return None if row[1] is None else str(row[1])

    def column_metadata_query(
        self, conn: Connection, table: str, columns: str
    ) -> tuple[str, dict[str, str | None]]:
        """Read complete modifiers, nullability and hash types from PostgreSQL's catalog once.

        A timestamp declared without a precision stores microseconds, so it is reported with
        the precision it has: ``timestamp(6) with time zone``.
        """
        parts = table.split(".")
        name = ".".join(parts[-2:])
        return (
            f"SELECT {columns} FROM (SELECT a.attname AS column_name, "
            "format_type(a.atttypid, CASE WHEN a.atttypmod < 0 AND a.atttypid IN "
            "('timestamp'::regtype, 'timestamptz'::regtype) THEN 6 ELSE a.atttypmod END) "
            "AS data_type, "
            "NULL AS numeric_precision, NULL AS numeric_scale, "
            "CASE WHEN a.attnotnull THEN 'NO' ELSE 'YES' END AS is_nullable, "
            "a.attnum AS ordinal_position FROM pg_attribute a "
            "WHERE a.attrelid=to_regclass(:name) AND a.attnum>0 AND NOT a.attisdropped "
            "AND (CAST(:catalog AS varchar) IS NULL OR :catalog=current_database())) columns "
            "ORDER BY ordinal_position",
            {"name": name, "catalog": parts[0] if len(parts) == 3 else None},
        )

    def erasure_metadata_table(self, table: str) -> str:
        """Preserve native case in regclass while keeping the catalog comparison literal."""
        parts = table.split(".")
        return ".".join(
            [*parts[:-2], *(quote_output_key(p, self.sqlglot_dialect) for p in parts[-2:])]
        )

    def full_column_types(self, conn: Connection, table: str) -> dict[str, str]:
        """Keep PostgreSQL modifiers, array element types and timestamp precision."""
        query, parameters = self.column_metadata_query(conn, table, "column_name, data_type")
        return {str(row[0]).lower(): str(row[1]) for row in conn.execute(text(query), parameters)}


def _scalar(conn: Connection, expression: str, oid: object) -> object:
    return conn.execute(text(f"SELECT {expression}"), {"oid": oid}).scalar_one()


def _view_query(conn: Connection, oid: object) -> str:
    return str(_scalar(conn, "pg_get_viewdef(:oid, true)", oid)).strip().rstrip(";")


def _create_table(conn: Connection, oid: object, qualified: str, *, partitioned: bool) -> str:
    """Columns with types, defaults and NOT NULL, then every constraint, as the catalog has them."""
    lines = [
        str(row[0])
        for row in conn.execute(
            text(
                "SELECT quote_ident(a.attname) || ' ' || format_type(a.atttypid, a.atttypmod) || "
                "COALESCE(' DEFAULT ' || pg_get_expr(d.adbin, d.adrelid), '') || "
                "CASE WHEN a.attnotnull THEN ' NOT NULL' ELSE '' END "
                "FROM pg_attribute a LEFT JOIN pg_attrdef d "
                "ON d.adrelid=a.attrelid AND d.adnum=a.attnum "
                "WHERE a.attrelid=:oid AND a.attnum>0 AND NOT a.attisdropped ORDER BY a.attnum"
            ),
            {"oid": oid},
        )
    ]
    lines += [
        f"CONSTRAINT {row[0]} {row[1]}"
        for row in conn.execute(
            text(
                "SELECT quote_ident(conname), pg_get_constraintdef(oid) FROM pg_constraint "
                "WHERE conrelid=:oid AND contype<>'n' ORDER BY contype, conname"
            ),
            {"oid": oid},
        )
    ]
    body = ",\n".join(f"    {line}" for line in lines)
    partition = (
        f" PARTITION BY {_scalar(conn, 'pg_get_partkeydef(:oid)', oid)}" if partitioned else ""
    )
    return f"CREATE TABLE {qualified} (\n{body}\n){partition}"


_ETL_INPUT_IS_VALID_DDL = """\
CREATE OR REPLACE FUNCTION pg_temp.etl_input_is_valid(v text, t text)
RETURNS boolean LANGUAGE plpgsql AS $f$
BEGIN
  IF v IS NULL THEN RETURN NULL; END IF;
  EXECUTE format('SELECT CAST($1 AS %s)', t) USING v;
  RETURN true;
EXCEPTION WHEN data_exception THEN RETURN false;
END $f$;"""
