"""Omitted seed fields retain declared types without changing blank cells, on every warehouse."""

import shutil
from contextlib import contextmanager
from uuid import uuid4

import pytest

from etl_craft.core.enums import SqlAction
from etl_craft.core.errors import MetadataError
from etl_craft.core.time import as_utc
from etl_craft.dialects.warehouse.metadata import same_type
from etl_craft.engine import locks
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.engine.task_store import LocalTaskStore
from etl_craft.handlers.resources import LocalLocker
from etl_craft.handlers.sql.seed import replace_seed
from etl_craft.handlers.sql.session import Session
from etl_craft.handlers.sql.tables import AUDIT_COLUMNS, declared_columns
from etl_craft.services.seeds import cast_rows, discover
from etl_craft.warehouse.connection import warehouse_dialect
from fixtures.requests import recorded_request

SEEN_AT = "2026-12-26 10:30:00.123456+05:30"


@contextmanager
def seed_session(w, target):
    locker = LocalLocker(w.engine_db, w.config)
    with (
        locks.target(target, w.catalog).hold(locker),
        selected_project(1),
        recorded_request(w.engine_db, "deploy"),
        w.warehouse.connect() as conn,
    ):
        session = Session(
            conn,
            warehouse_dialect(w.config),
            catalog=w.catalog,
            action=SqlAction.CREATE_TABLE,
            target_object=target,
            task_run_id=0,
            params={},
        )
        session.protection_store = LocalTaskStore.standalone(w.engine_db, w.config, locker)
        try:
            yield session
        finally:
            session.sweep()
        conn.commit()


def check_omitted_seed_columns(w):
    dialect = warehouse_dialect(w.config)
    name = "seed_" + uuid4().hex[:12]
    folder = w.config.project_dir / "seeds" / w.catalog / w.schema / name
    folder.mkdir(parents=True)
    (folder / "columns.csv").write_text(
        "COLUMN_NAME|DATA_TYPE|KEY_FLAG\n"
        "id|INTEGER|Y\n"
        "name|VARCHAR|N\n"
        "code|VARCHAR(40)|N\n"
        "upload_id|BIGINT|N\n"
        "seen_at|TIMESTAMP(6) WITH TIME ZONE|N\n"
    )
    path = folder / "data.csv"
    path.write_text(f"id|name|seen_at\n1||{SEEN_AT}\n2|Ada|{SEEN_AT}\n")
    (seed,) = discover(w.config)
    merge = (SqlAction.SCD2_MERGE, ("name", "code"))
    try:
        with seed_session(w, f"{w.schema}.{name}") as session:
            values = cast_rows(session.conn, seed, session.dialect)
            assert [
                (row["id"], row["name"], row["code"], row["upload_id"])
                for row in ({key.lower(): value for key, value in row.items()} for row in values)
            ] == [(1, "", None, None), (2, "Ada", None, None)]
            replace_seed(session, seed.columns, values, merge, "seed-deployer")
            declared = declared_columns(session, seed.columns, AUDIT_COLUMNS[SqlAction.SCD2_MERGE])
            stored = dialect.full_column_types(session.conn, session.target)
        for column, kind in declared.items():
            expected, found = dialect.evolution_column_type(kind), stored[column.lower()]
            assert same_type(expected, found, dialect.sqlglot_dialect), (column, kind, found)
        assert w.rows(f"SELECT id,name,code,upload_id FROM {w.name(name)} ORDER BY id") == [
            (1, "", None, None),
            (2, "Ada", None, None),
        ]
        seen = w.rows(f"SELECT DISTINCT seen_at FROM {w.name(name)}")
        assert [as_utc(value) for (value,) in seen] == [as_utc(SEEN_AT)]
        for header, column, remedy in [
            ("name", "id", "include"),
            ("id|foreign", "foreign", "declare"),
        ]:
            path.write_text(header + "\n")
            with pytest.raises(MetadataError) as error:
                seed.rows()
            assert all(part in str(error.value) for part in (seed.target, column, remedy))
    finally:
        shutil.rmtree(folder)
        with w.warehouse.begin() as conn:
            conn.exec_driver_sql(f"DROP TABLE IF EXISTS {w.name(name)}")
