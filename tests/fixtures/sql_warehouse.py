"""A warehouse, an Engine DB and a project directory for running SQL tasks, on each warehouse.

``sql_world`` is parametrized over DuckDB (a file, no services), PostgreSQL, Trino over Iceberg
and DuckDB over Iceberg; each case carries its suite marker and works in a schema of its own.
``@warehouses(...)`` narrows a test to the warehouses it applies to: release suites refuse
skipped tests, so a case that does not apply to a warehouse is never collected for it.
``SqlWorld.task(...)`` adds a SQL task to pipeline P and returns the ``TaskContext`` a task
process would build for it.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Engine

from etl_craft.config import ConnectionProfile, ConnectorConfig, SourceConfig
from etl_craft.core.enums import SecretsSource, TableFormat
from etl_craft.core.text import qualify
from etl_craft.engine import transitions
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.handlers import sql
from etl_craft.handlers.registry import HandlerResult, TaskContext
from etl_craft.warehouse.connection import build_warehouse_engine, warehouse_dialect
from fixtures.engine_db import prepared_sqlite_engine_db
from fixtures.metadata import add_pipeline, add_task, pipeline_project_id, start_run
from fixtures.services import (
    MINIO_PASSWORD,
    MINIO_USER,
    POSTGRES_DB,
    POSTGRES_PASSWORD,
    POSTGRES_USER,
    namespace,
    require,
)

SECRET_VAR = "ETL_CRAFT_TEST_SQL_WAREHOUSE_SECRET"


@dataclass
class SqlWorld:
    """A warehouse schema to write into, and the Engine DB rows SQL tasks are defined in."""

    kind: str
    config: ConnectorConfig
    engine_db: Engine
    warehouse: Engine
    catalog: str
    schema: str
    pipeline_id: int
    pipeline_run_id: int
    refresh_type: str = "INCREMENTAL"
    tasks: dict[str, int] = field(default_factory=dict)
    storage: dict[str, str] = field(default_factory=dict)
    """Storage parameters every table-writing task gets unless it sets its own, such as a
    customer EXTERNAL_VOLUME; each target then has its own BASE_LOCATION under the schema."""

    @property
    def project(self) -> Path:
        """The project directory, holding ``sql_scripts/``."""
        return self.config.project_dir

    def name(self, table: str) -> str:
        """Return ``catalog.schema.table``, or ``schema.table`` on a generic warehouse."""
        if self.kind.startswith("generic_"):
            return f"{self.schema}.{table}"
        return f"{self.catalog}.{self.schema}.{table}"

    def identity(self, table: str) -> str:
        """Return the full name under which etl-craft records a table."""
        return f"{self.catalog}.{self.schema}.{table}"

    @property
    def text_type(self) -> str:
        """A text column's type; standard SQL asks for a length."""
        if self.kind.startswith("generic_"):
            return "VARCHAR(1000)"
        return warehouse_dialect(self.config).string_type

    def typed(self, value: object, kind: str) -> str:
        """Cast one literal or expression; MySQL has its own names for the standard's types."""
        if self.kind == "generic_mysql":
            kind = {"INTEGER": "SIGNED", "BIGINT": "SIGNED"}.get(kind, kind).replace(
                "VARCHAR", "CHAR"
            )
        return f"CAST({value} AS {kind})"

    def execute(self, sql_text: str, **params: Any) -> None:
        """Run a statement on the warehouse, committed."""
        with self.warehouse.begin() as conn:
            conn.execute(text(sql_text), params)

    def rows(self, sql_text: str, **params: Any) -> list[tuple[Any, ...]]:
        """Return every row ``sql_text`` selects, as tuples."""
        with self.warehouse.connect() as conn:
            return [tuple(row) for row in conn.execute(text(sql_text), params)]

    def columns(self, table: str) -> list[str]:
        """Return a table's column names in order, lower case, from a SELECT of no rows."""
        with self.warehouse.connect() as conn:
            result = conn.execute(text(f"SELECT * FROM {self.name(table)} WHERE 1 = 0"))
            return [str(key).lower() for key in result.keys()]  # noqa: SIM118 - result, not dict

    def tables(self) -> list[str]:
        """Return the tables in the schema, lower case."""
        rows = self.rows(
            "SELECT table_name FROM information_schema.tables WHERE lower(table_schema) = "
            "lower(:schema)",
            schema=self.schema,
        )
        return sorted(str(row[0]).lower() for row in rows)

    def task(
        self,
        code: str,
        *,
        run_id: int | None = None,
        load_rules: tuple[object, ...] = (),
        **params: str,
    ) -> TaskContext:
        """Add (or reuse) SQL task ``code`` with ``params``; return its task context.

        A bare ``TARGET_OBJECT`` table is written as ``<schema>.<table>``; a qualified one is kept.
        """
        if "TARGET_OBJECT" in params and "." not in params["TARGET_OBJECT"]:
            params["TARGET_OBJECT"] = f"{self.schema}.{params['TARGET_OBJECT']}"
        params = self._with_storage(params)
        stored_params = dict(params)
        if "TARGET_OBJECT" in stored_params:
            stored_params["TARGET_OBJECT"] = qualify(stored_params["TARGET_OBJECT"], self.catalog)
        with self.engine_db.begin() as conn:
            if code not in self.tasks:
                self.tasks[code] = add_task(conn, self.pipeline_id, code, "SQL", **stored_params)
            else:
                conn.execute(
                    text("DELETE FROM CFG_TASK_PARAMETERS WHERE TASK_ID = :t"),
                    {"t": self.tasks[code]},
                )
                from fixtures.metadata import set_task_target

                set_task_target(conn, self.tasks[code], stored_params.get("TARGET_OBJECT"))
                for name, value in params.items():
                    if name == "TARGET_OBJECT":
                        continue
                    conn.execute(
                        text(
                            "INSERT INTO CFG_TASK_PARAMETERS (TASK_ID, PARAMETER_NAME, "
                            "PARAMETER_VALUE) VALUES (:t, :n, :v)"
                        ),
                        {"t": self.tasks[code], "n": name, "v": value},
                    )
            pipeline_run_id = run_id or self.pipeline_run_id
            binding = transitions.find_or_create_task_run(conn, self.tasks[code], pipeline_run_id)
            started_at = conn.execute(
                text("SELECT START_DATE AS started_at FROM AUD_TASK_RUN_LOG WHERE TASK_RUN_ID=:id"),
                {"id": binding.task_run_id},
            ).scalar_one()
            conn.execute(
                text("DELETE FROM CFG_LOAD_RULES WHERE TASK_ID = :t"),
                {"t": self.tasks[code]},
            )
            for rule in load_rules:
                conn.execute(
                    text(
                        "INSERT INTO CFG_LOAD_RULES "
                        "(PIPELINE_ID, TASK_ID, COLUMN_NAME, PROBLEM, ACTION, ROW_LIMIT, "
                        "DATE_FORMAT, TIME_ZONE, ACTIVE_FLAG) "
                        "VALUES (:p, :t, :col, :prob, :act, :lim, :fmt, :tz, 'Y')"
                    ),
                    {
                        "p": self.pipeline_id,
                        "t": self.tasks[code],
                        "col": rule.column_name,
                        "prob": str(rule.problem),
                        "act": str(rule.action),
                        "lim": None if rule.row_limit is None else str(rule.row_limit),
                        "fmt": rule.date_format,
                        "tz": rule.time_zone,
                    },
                )
        return TaskContext(
            config=self.config,
            pipeline_id=self.pipeline_id,
            pipeline_code="P",
            task_id=self.tasks[code],
            task_code=code,
            pipeline_run_id=pipeline_run_id,
            task_run_id=binding.task_run_id,
            attempt=1,
            started_at=started_at,
            handler="SQL",
            refresh_type=self.refresh_type,
            task_params=params,
        )

    def run(
        self,
        code: str,
        *,
        load_rules: tuple[object, ...] = (),
        **params: str,
    ) -> HandlerResult:
        """Define task ``code`` with ``params`` and run it."""
        with self.engine_db.connect() as conn:
            project_id = pipeline_project_id(conn, self.pipeline_id)
        with selected_project(project_id):
            return sql.run(self.task(code, load_rules=load_rules, **params), self.engine_db)

    def _with_storage(self, params: dict[str, str]) -> dict[str, str]:
        unstored = {"CREATE_VIEW", "DROP_TABLE", "DELETE_ROWS"}
        target = params.get("TARGET_OBJECT")
        native = (params.get("TABLE_FORMAT") or "").upper() == "NATIVE"
        if not self.storage or not target or native or params.get("SQL_ACTION") in unstored:
            return params
        if any(name in params for name in self.storage):
            return params
        place = {"BASE_LOCATION": f"etl_craft_tests/{self.schema}/{target.split('.')[-1]}"}
        return {**self.storage, **place, **params}

    def setup(self, table: str, select: str, writer: str) -> HandlerResult:
        """Declare ``table``'s contract with ``select``'s columns, then create it with SETUP_TABLE.

        The audit columns are those ``writer`` needs.
        """
        self.declare(table, select)
        return self.run(
            f"setup_{table}", SQL_ACTION="SETUP_TABLE", TARGET_OBJECT=table, SETUP_FOR=writer
        )

    def declare(self, table: str, select: str) -> None:
        """Write ``table``'s columns.csv contract from the columns and types ``select`` returns.

        A table that already has a contract keeps it.
        """
        from etl_craft.services.source_columns import warehouse_columns
        from fixtures.metadata import add_source_column

        target = qualify(table if "." in table else f"{self.schema}.{table}", self.catalog)
        with self.engine_db.connect() as conn:
            known = conn.execute(
                text(
                    "SELECT COUNT(*) FROM CFG_COLUMNS c JOIN CFG_TABLES t ON t.TABLE_ID=c.TABLE_ID "
                    "WHERE lower(t.SCHEMA_NAME)=lower(:s) AND lower(t.TABLE_NAME)=lower(:t) "
                    "AND c.ACTIVE_FLAG='Y'"
                ),
                {"s": target.split(".")[-2], "t": target.split(".")[-1]},
            ).scalar_one()
        if known:
            return
        shape = f"{target.split('.')[-1]}_contract_shape"
        self.execute(f"CREATE TABLE {self.name(shape)} AS SELECT * FROM ({select}) s WHERE 1 = 0")
        try:
            with self.warehouse.connect() as conn:
                columns = warehouse_columns(conn, self.config, f"{self.schema}.{shape}")
        finally:
            self.execute(f"DROP TABLE {self.name(shape)}")
            # A pooled DuckDB connection would keep the file locked against task processes.
            self.warehouse.dispose()
        with self.engine_db.begin() as conn:
            for column in columns:
                add_source_column(
                    conn, target, column.column_name, column.data_type, column.column_position
                )

    def finish(self, code: str, status: str = "SUCCESS") -> None:
        """Record task ``code`` ended under the current run."""
        with self.engine_db.begin() as conn:
            binding = transitions.find_or_create_task_run(
                conn, self.tasks[code], self.pipeline_run_id
            )
            transitions.finish_task_run(conn, binding.task_run_id, status=status)

    def new_run(self, ended: str = "SUCCESS") -> int:
        """End the current pipeline run as ``ended`` and start another; return its id."""
        with self.engine_db.begin() as conn:
            transitions.finalize_pipeline_run(conn, self.pipeline_run_id, ended)
            self.pipeline_run_id = start_run(conn, self.pipeline_id)
        return self.pipeline_run_id


def _config(tmp_path: Path, profile: ConnectionProfile) -> ConnectorConfig:
    project = tmp_path / "etl-craft"
    (project / "sql_scripts").mkdir(parents=True, exist_ok=True)
    engine = ConnectionProfile("ENGINE", "dev", "jdbc:sqlite:engine.db", "", "NONE")
    return ConnectorConfig(
        project="default",
        privacy_hmac_secret="ETL_CRAFT_TEST_PRIVACY_SECRET",
        source=SourceConfig(type=SecretsSource.ENVIRONMENT),
        engine=engine,
        warehouse=profile,
        config_path=project / "craft-connector.yml",
    )


def _profile(
    jdbc_url: str, user: str = "", auth_mode: str = "NONE", **extra: str
) -> ConnectionProfile:
    return ConnectionProfile("WAREHOUSE", "dev", jdbc_url, user, auth_mode, dict(extra))


WAREHOUSES = (
    pytest.param("duckdb", marks=pytest.mark.warehouse_duckdb),
    pytest.param("postgres", marks=pytest.mark.warehouse_postgres),
    pytest.param("trino_iceberg", marks=pytest.mark.warehouse_trino_iceberg),
    pytest.param("duckdb_iceberg", marks=pytest.mark.warehouse_duckdb_iceberg),
)


MYSQL_URL = os.environ.get("ETL_CRAFT_TEST_GENERIC_MYSQL")
"""``host:port/database`` of a MySQL server with root password ``probe``; CI has none."""

GENERIC = (
    pytest.param("generic_duckdb", marks=pytest.mark.warehouse_duckdb),
    pytest.param("generic_postgres", marks=pytest.mark.warehouse_postgres),
    *([pytest.param("generic_mysql", marks=pytest.mark.warehouse_duckdb)] if MYSQL_URL else []),
)
"""Databases reached as ``jdbc:generic:``, with nothing but standard SQL."""

on_generic = pytest.mark.parametrize("sql_world", GENERIC, indirect=True)
everywhere = pytest.mark.parametrize("sql_world", (*WAREHOUSES, *GENERIC), indirect=True)


def warehouses(*kinds: str) -> pytest.MarkDecorator:
    """Parametrize ``sql_world`` with ``kinds`` only, each with its suite marker."""
    everything = (*WAREHOUSES, *GENERIC)
    known = [param.values[0] for param in everything]
    unknown = sorted(set(kinds) - set(known))
    if unknown:
        raise ValueError(f"unknown warehouses {unknown}; use {known}")
    chosen = [param for param in everything if param.values[0] in kinds]
    return pytest.mark.parametrize("sql_world", chosen, indirect=True)


@pytest.fixture(params=WAREHOUSES)
def sql_world(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sqlite_schema_template: Path,
    engine_actor: None,
) -> Iterator[SqlWorld]:
    """A fresh schema on each warehouse in turn, with an Engine DB and pipeline P."""
    monkeypatch.setenv("ETL_CRAFT_TEST_PRIVACY_SECRET", "test-only-project-privacy")
    kind = request.param
    schema = namespace("t")
    if kind == "duckdb":
        config = _config(tmp_path, _profile(f"jdbc:duckdb:{tmp_path / 'warehouse.duckdb'}"))
        catalog = "warehouse"
    elif kind == "postgres":
        pg = require("postgres")
        monkeypatch.setenv(SECRET_VAR, POSTGRES_PASSWORD)
        config = _config(
            tmp_path,
            _profile(
                f"jdbc:postgresql://{pg.address}/{POSTGRES_DB}",
                POSTGRES_USER,
                "PASSWORD",
                secret_var=SECRET_VAR,
            ),
        )
        catalog = POSTGRES_DB
    elif kind.startswith("generic_"):
        config, catalog = _generic_config(kind, tmp_path, monkeypatch)
    elif kind == "trino_iceberg":
        trino = require("trino")
        config = _config(
            tmp_path, _profile(f"jdbc:trino://{trino.address}/iceberg/{schema}", "etl")
        )
        config = replace(config, warehouse_table_format=TableFormat.ICEBERG)
        catalog = "iceberg"
    else:
        rest = require("iceberg_rest")
        minio = require("minio")
        config = _config(
            tmp_path,
            _profile(
                "jdbc:duckdb:",
                catalog="lake",
                catalog_uri=rest.http_url,
                iceberg_warehouse="s3://warehouse/",
                s3_endpoint=minio.address,
                s3_region="us-east-1",
                s3_url_style="path",
                s3_use_ssl="false",
                s3_key_id=MINIO_USER,
                s3_secret="ETL_CRAFT_TEST_S3_SECRET",
            ),
        )
        config = replace(config, warehouse_table_format=TableFormat.ICEBERG)
        catalog = "lake"
    monkeypatch.setenv("ETL_CRAFT_TEST_S3_SECRET", MINIO_PASSWORD)
    engine_db = prepared_sqlite_engine_db(config.project_dir, sqlite_schema_template).engine
    with engine_db.begin() as conn:
        pipeline_id = add_pipeline(conn, "P", refresh_type="INCREMENTAL")
        run_id = start_run(conn, pipeline_id)
    warehouse = build_warehouse_engine(config)
    with warehouse.begin() as conn:
        conn.execute(
            text(
                f"CREATE SCHEMA {catalog}.{schema}"
                if kind != "postgres" and not kind.startswith("generic_")
                else f"CREATE SCHEMA {schema}"
                + (" COLLATE utf8mb4_0900_bin" if kind == "generic_mysql" else "")
            )
        )
    # From here on the profile names its schema, as a real one does.
    warehouse.dispose()
    profile = replace(config.warehouse, schema=schema)
    config = replace(config, warehouse=profile)
    warehouse = build_warehouse_engine(config)
    world = SqlWorld(kind, config, engine_db, warehouse, catalog, schema, pipeline_id, run_id)
    try:
        yield world
    finally:
        _drop_schema(world)
        warehouse.dispose()
        engine_db.dispose()


def _generic_config(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[ConnectorConfig, str]:
    if kind == "generic_duckdb":
        address = f"jdbc:generic:duckdb:///{tmp_path / 'warehouse.duckdb'}"
        return _config(tmp_path, _profile(address)), "warehouse"
    if kind == "generic_mysql":
        assert MYSQL_URL is not None
        address, user, password = f"jdbc:generic:mysql+pymysql://{MYSQL_URL}", "root", "probe"
        catalog = MYSQL_URL.rsplit("/", 1)[-1]
    else:
        host = require("postgres").address
        address = f"jdbc:generic:postgresql+psycopg://{host}/{POSTGRES_DB}"
        user, password, catalog = POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB
    monkeypatch.setenv(SECRET_VAR, password)
    return _config(tmp_path, _profile(address, user, "PASSWORD", secret_var=SECRET_VAR)), catalog


def _drop_schema(world: SqlWorld) -> None:
    if world.kind == "generic_mysql":
        world.execute(f"DROP SCHEMA {world.schema}")
        return
    if world.kind.startswith("generic_"):
        world.execute(f"DROP SCHEMA {world.schema} CASCADE")
        return
    if world.kind == "postgres":
        world.execute(f"DROP SCHEMA IF EXISTS {world.schema} CASCADE")
        return
    # Names as stored: an Iceberg catalog matches them case-sensitively.
    rows = world.rows(
        "SELECT table_name, table_type FROM information_schema.tables WHERE lower(table_schema) = "
        "lower(:schema)",
        schema=world.schema,
    )
    # Views first: they may select from the tables.
    for table, kind in sorted(rows, key=lambda row: str(row[1]).upper() != "VIEW"):
        keyword = "VIEW" if str(kind).upper() == "VIEW" else "TABLE"
        world.execute(f"DROP {keyword} IF EXISTS {world.name(str(table))}")
    if world.kind == "duckdb":
        world.execute(f"DROP SCHEMA IF EXISTS {world.catalog}.{world.schema} CASCADE")
    else:
        world.execute(f"DROP SCHEMA IF EXISTS {world.catalog}.{world.schema}")


def run_killed_sql(context, point):
    """Exit at a warehouse boundary using a fresh child connection and explicit actor."""
    import os

    from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
    from etl_craft.dialects.engine import build_engine

    os.environ["ETL_CRAFT_FAULT"] = point + ":kill"
    with acting_as(SYSTEM_ACTOR):
        sql.run(context, build_engine(context.config))
