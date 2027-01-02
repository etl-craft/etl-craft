"""Replacement failures retain old rows and definitions on every local warehouse."""

import pytest

from fixtures.sql_replacement import check_replacement_failure
from fixtures.sql_warehouse import warehouses


@pytest.mark.parametrize("action", ["CREATE_TABLE", "OVERWRITE_TABLE"])
def test_replacement_faults_and_write_errors_retain_the_original(sql_world, action):
    check_replacement_failure(sql_world, "daily", action)


@warehouses("duckdb_iceberg")
@pytest.mark.parametrize("action", ["CREATE_TABLE", "OVERWRITE_TABLE"])
def test_failed_restore_leaves_a_durable_backup(sql_world, action, monkeypatch):
    from etl_craft.core.errors import HandlerError
    from etl_craft.handlers.sql.session import Session

    w = sql_world
    if action == "OVERWRITE_TABLE":
        w.setup("daily", "SELECT 1 AS id", action)
    params = {"SQL_ACTION": action, "TARGET_OBJECT": "daily"}
    w.run("daily", SELECT_QUERY="SELECT 1 AS id", **params)
    before = w.rows(f"SELECT * FROM {w.name('daily')}")
    original_run = Session.run
    original_rename = Session.rename

    def refuse_restore(session, sql, params=None, *, step, **kwargs):
        if step == "restore original rows":
            raise HandlerError("restore write unavailable")
        return original_run(session, sql, params, step=step, **kwargs)

    def refuse_rename(session, source, target):
        if "__etl_keep_" in source:
            raise HandlerError("restore rename unavailable")
        return original_rename(session, source, target)

    with monkeypatch.context() as patch:
        patch.setenv("ETL_CRAFT_FAULT", "sql.replace.after_publish")
        patch.setattr(Session, "run", refuse_restore)
        patch.setattr(Session, "rename", refuse_rename)
        with pytest.raises(HandlerError, match=r"restoration failed.*retained at.*Restore"):
            w.run("daily", SELECT_QUERY="SELECT 2 AS id", **params)
    keep = [table for table in w.tables() if "__etl_keep_" in table]
    assert len(keep) == 1
    assert w.rows(f"SELECT * FROM {w.name(keep[0])}") == before


@warehouses("trino_iceberg", "duckdb_iceberg")
def test_cleanup_failure_cannot_undo_nontransactional_publication(sql_world, monkeypatch):
    from etl_craft.core.errors import HandlerError
    from etl_craft.handlers.sql.session import Session
    from etl_craft.warehouse.connection import warehouse_dialect

    w = sql_world
    assert warehouse_dialect(w.config).replace_strategy != "transactional"
    params = {"SQL_ACTION": "CREATE_TABLE", "TARGET_OBJECT": "daily"}
    w.run("daily", SELECT_QUERY="SELECT 1 AS id", **params)
    original = Session.drop

    def unavailable_cleanup(session, name):
        if "etl_stage_" in name or "__etl_keep_" in name:
            raise HandlerError("cleanup unavailable")
        return original(session, name)

    with monkeypatch.context() as patch:
        patch.setattr(Session, "drop", unavailable_cleanup)
        result = w.run("daily", SELECT_QUERY="SELECT 2 AS id", **params)
    assert result.insert_count == 1
    assert w.rows(f"SELECT id FROM {w.name('daily')}") == [(2,)]


@warehouses("trino_iceberg", "duckdb_iceberg")
def test_scratch_leftover_recorded_and_dropped_on_next_attempt(sql_world, monkeypatch, caplog):
    import logging

    from sqlalchemy import text
    from sqlalchemy.engine import Connection
    from sqlalchemy.exc import OperationalError

    from etl_craft.core.enums import ScratchEventKind
    from etl_craft.core.errors import HandlerError

    w = sql_world
    params = {"SQL_ACTION": "CREATE_TABLE", "TARGET_OBJECT": "daily"}
    w.run("daily", SELECT_QUERY="SELECT 1 AS id", **params)

    original_execute = Connection.execute
    fail_drops = True

    def failing_drop(conn, statement, *args, **kwargs):
        sql_text = str(statement)
        if (
            fail_drops
            and "DROP TABLE IF EXISTS" in sql_text
            and ("etl_stage_" in sql_text or "__etl_keep_" in sql_text)
        ):
            raise OperationalError(sql_text, {}, Exception("catalog drop failed"))
        return original_execute(conn, statement, *args, **kwargs)

    with (
        caplog.at_level(logging.ERROR, logger="etl_craft.handlers.sql.session"),
        monkeypatch.context() as patch,
    ):
        patch.setattr(Connection, "execute", failing_drop)
        w.run("daily", SELECT_QUERY="SELECT 2 AS id", **params)

    with w.engine_db.connect() as conn:
        left = conn.execute(
            text(
                "SELECT SCRATCH_OBJECT AS scratch_object, EVENT_TYPE AS event_kind, "
                "ERROR_MESSAGE AS error_message FROM AUD_SCRATCH_LEFTOVERS ORDER BY "
                "SCRATCH_LEFTOVER_ID"
            )
        ).all()
    assert len(left) >= 1
    assert all(row.event_kind == ScratchEventKind.LEFT_BEHIND for row in left)
    assert any("catalog drop failed" in (row.error_message or "") for row in left)
    leftover_names = [row.scratch_object for row in left]
    assert any(name in rec.getMessage() for name in leftover_names for rec in caplog.records)

    with monkeypatch.context() as patch:
        patch.setattr(Connection, "execute", failing_drop)
        with pytest.raises(HandlerError, match=r"could not drop leftover scratch table.*retry"):
            w.run("daily", SELECT_QUERY="SELECT 3 AS id", **params)
    assert w.rows(f"SELECT id FROM {w.name('daily')}") == [(2,)]

    fail_drops = False
    w.run("daily", SELECT_QUERY="SELECT 4 AS id", **params)
    assert w.rows(f"SELECT id FROM {w.name('daily')}") == [(4,)]
    tables_after = set(w.tables())
    for name in leftover_names:
        assert name.rsplit(".", 1)[-1].lower() not in tables_after
    with w.engine_db.connect() as conn:
        events = conn.execute(
            text(
                "SELECT SCRATCH_OBJECT AS scratch_object, EVENT_TYPE AS event_kind "
                "FROM AUD_SCRATCH_LEFTOVERS ORDER BY SCRATCH_LEFTOVER_ID"
            )
        ).all()
    dropped = {row.scratch_object for row in events if row.event_kind == ScratchEventKind.DROPPED}
    assert set(leftover_names).issubset(dropped)


@warehouses("trino_iceberg", "duckdb_iceberg")
@pytest.mark.parametrize("action", ["CREATE_TABLE", "OVERWRITE_TABLE"])
def test_partitioned_iceberg_replacement_preserves_or_refuses(sql_world, action):
    from sqlalchemy import create_engine, text

    from etl_craft.core.errors import HandlerError
    from fixtures.services import require
    from fixtures.sql_replacement import definition

    w = sql_world
    if action == "OVERWRITE_TABLE":
        w.setup("daily", "SELECT 1 AS id", action)
    params = {"SQL_ACTION": action, "TARGET_OBJECT": "daily"}
    w.run("daily", SELECT_QUERY="SELECT 1 AS id", **params)
    before_rows = w.rows(f"SELECT * FROM {w.name('daily')}")
    trino = require("trino")
    engine = create_engine(f"trino://etl@{trino.address}/iceberg/{w.schema}")
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    f"CREATE TABLE iceberg.{w.schema}.partitioned "
                    f"WITH (partitioning = ARRAY['id']) AS SELECT * FROM iceberg.{w.schema}.daily"
                )
            )
            conn.execute(text(f"DROP TABLE iceberg.{w.schema}.daily"))
            conn.execute(text(f"ALTER TABLE iceberg.{w.schema}.partitioned RENAME TO daily"))
        before = definition(w, "daily", comment=True)
        assert "partitioning" in before
        if w.kind == "duckdb_iceberg" and action == "CREATE_TABLE":
            with pytest.raises(HandlerError, match="cannot preserve partitioning"):
                w.run("daily", SELECT_QUERY="SELECT 2 AS id", **params)
            assert w.rows(f"SELECT * FROM {w.name('daily')}") == before_rows
        else:
            w.run("daily", SELECT_QUERY="SELECT 2 AS id", **params)
            assert w.rows(f"SELECT id FROM {w.name('daily')}") == [(2,)]
        assert definition(w, "daily") == before
    finally:
        engine.dispose()


@warehouses("duckdb", "postgres")
def test_transactional_cleanup_failure_rolls_back_replacement(sql_world, monkeypatch):
    from etl_craft.core.errors import HandlerError
    from etl_craft.handlers.sql.session import Session

    w = sql_world
    params = {"SQL_ACTION": "CREATE_TABLE", "TARGET_OBJECT": "daily"}
    w.run("daily", SELECT_QUERY="SELECT 1 AS id", **params)
    original = Session.drop

    def unavailable_cleanup(session, name):
        if "etl_stage_" in name:
            raise HandlerError("cleanup unavailable")
        return original(session, name)

    with monkeypatch.context() as patch:
        patch.setattr(Session, "drop", unavailable_cleanup)
        with pytest.raises(HandlerError, match="cleanup unavailable"):
            w.run("daily", SELECT_QUERY="SELECT 2 AS id", **params)
    assert w.rows(f"SELECT id FROM {w.name('daily')}") == [(1,)]


def test_replacement_uses_target_schema_instead_of_connection_default(sql_world, monkeypatch):
    from etl_craft.core.errors import InjectedFaultError
    from etl_craft.warehouse.connection import warehouse_dialect

    w = sql_world
    other = f"{w.schema}_other"
    schema = other if w.kind == "postgres" else f"{w.catalog}.{other}"
    target = f"{w.catalog}.{other}.outside"
    w.execute(f"CREATE SCHEMA {schema}")
    params = {"SQL_ACTION": "CREATE_TABLE", "TARGET_OBJECT": f"{other}.outside"}
    try:
        w.run("outside", SELECT_QUERY="SELECT 1 AS id", **params)
        assert w.rows(f"SELECT id FROM {target}") == [(1,)]
        w.run("outside", SELECT_QUERY="SELECT 2 AS id", **params)
        assert w.rows(f"SELECT id FROM {target}") == [(2,)]
        assert "outside" not in w.tables()
        point = (
            "before_publish"
            if warehouse_dialect(w.config).replace_strategy == "create_or_replace"
            else "after_publish"
        )
        with monkeypatch.context() as patch:
            patch.setenv("ETL_CRAFT_FAULT", f"sql.replace.{point}")
            with pytest.raises(InjectedFaultError):
                w.run("outside", SELECT_QUERY="SELECT 3 AS id", **params)
        assert w.rows(f"SELECT id FROM {target}") == [(2,)]
    finally:
        tables = w.rows(
            "SELECT table_name FROM information_schema.tables WHERE lower(table_schema) = "
            "lower(:schema)",
            schema=other,
        )
        for (table,) in tables:
            w.execute(f"DROP TABLE IF EXISTS {w.catalog}.{other}.{table}")
        cascade = " CASCADE" if w.kind in {"postgres", "duckdb"} else ""
        w.execute(f"DROP SCHEMA {schema}{cascade}")
