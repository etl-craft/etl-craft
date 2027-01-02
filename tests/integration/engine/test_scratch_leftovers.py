"""Failed warehouse scratch drops are audited, cleaned under target lock, or fail the next try."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import OperationalError

from etl_craft.config import ConnectionProfile
from etl_craft.core.actor import current_actor
from etl_craft.core.enums import AuthMode, ScratchEventKind, SqlAction
from etl_craft.core.errors import HandlerError
from etl_craft.core.ownership import attempt_holder
from etl_craft.dialects.warehouse.duckdb import DuckDBWarehouse
from etl_craft.engine import resource_locks, transitions
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.handlers import sql
from etl_craft.handlers.registry import TaskContext
from etl_craft.warehouse.connection import build_warehouse_engine
from fixtures.metadata import add_pipeline, add_task, start_run


def _config_with_duckdb(engine_db, tmp_path):
    warehouse_path = tmp_path / "warehouse.duckdb"
    profile = ConnectionProfile(
        section="Warehouse",
        name="test",
        jdbc_url=f"jdbc:duckdb:{warehouse_path}",
        schema="main",
        user="",
        auth_mode=AuthMode.NONE,
    )
    return replace(engine_db.config, warehouse=profile)


def _run_task(engine_db, config, pipeline_id, task_id, select_sql, action=SqlAction.CREATE_TABLE):
    with engine_db.engine.begin() as conn:
        pipeline_run_id = start_run(conn, pipeline_id)
        summary = transitions.find_or_create_task_run(conn, task_id, pipeline_run_id)
        attempt_id = transitions.queue_attempt(conn, summary.task_run_id, current_actor())
        transitions.claim_attempt(
            conn,
            attempt_id,
            current_actor(),
            owner="worker",
            lease_expires_at=datetime.now(UTC) + timedelta(minutes=1),
        )
        transitions.start_attempt(conn, attempt_id, current_actor(), owner="worker")
        task_run_id = summary.task_run_id
    context = TaskContext(
        config=config,
        pipeline_id=pipeline_id,
        pipeline_code="P",
        task_id=task_id,
        task_code="load",
        handler="SQL",
        pipeline_run_id=pipeline_run_id,
        task_run_id=task_run_id,
        attempt_id=attempt_id,
        owner="worker",
        attempt=1,
        refresh_type="INCREMENTAL",
        task_params={
            "SQL_ACTION": action,
            "TARGET_OBJECT": "main.daily",
            "SELECT_QUERY": select_sql,
        },
        started_at=datetime.now(UTC),
    )
    holder = resource_locks.Holder(
        attempt_holder(attempt_id, "worker"), "worker", current_actor(), attempt_id
    )
    try:
        with resource_locks.holder_scope(holder):
            result = sql.run(context, engine_db.engine)
    finally:
        with engine_db.engine.begin() as conn:
            transitions.finish_attempt(conn, attempt_id, "SUCCESS", current_actor(), owner="worker")
            transitions.finish_run(conn, pipeline_run_id, "SUCCESS", current_actor())
    return attempt_id, task_run_id, result


def test_scratch_leftover_recorded_dropped_and_refused_when_undroppable(
    engine_db, tmp_path, monkeypatch, caplog
):
    config = _config_with_duckdb(engine_db, tmp_path)
    with engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        task = add_task(
            conn,
            pipeline,
            "load",
            "SQL",
            SQL_ACTION=SqlAction.CREATE_TABLE,
            TARGET_OBJECT="main.daily",
            SELECT_QUERY="SELECT 1 AS id",
        )

    # Seed the target table so APPEND_TABLE can write and undroppable leftovers block later writes.
    seed_wh = build_warehouse_engine(config)
    try:
        with seed_wh.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE main.daily (id BIGINT, EC_PIPELINE_RUN_ID BIGINT, "
                    "EC_CREATED_AT TIMESTAMP, EC_TASK_RUN_ID BIGINT, EC_PIPELINE_ID BIGINT, "
                    "EC_ROW_ID BIGINT)"
                )
            )
            conn.execute(text("INSERT INTO main.daily (id) VALUES (1)"))
    finally:
        seed_wh.dispose()

    # Simulate a warehouse dialect whose scratch tables persist outside a session.
    monkeypatch.setattr(DuckDBWarehouse, "temporary_tables", False)
    original_execute = Connection.execute
    fail_drops = True

    def failing_scratch_drop(conn, statement, *args, **kwargs):
        sql_text = str(statement)
        if fail_drops and "DROP TABLE IF EXISTS" in sql_text and "etl_stage_" in sql_text:
            conn.commit()
            raise OperationalError(sql_text, {}, Exception("warehouse drop permission denied"))
        return original_execute(conn, statement, *args, **kwargs)

    with (
        caplog.at_level(logging.ERROR, logger="etl_craft.handlers.sql.session"),
        monkeypatch.context() as patch,
    ):
        patch.setattr(Connection, "execute", failing_scratch_drop)
        with pytest.raises(HandlerError):
            _run_task(engine_db, config, pipeline, task, "SELECT 2 AS id", SqlAction.APPEND_TABLE)

    with engine_db.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT TARGET_NAME AS target_object, SCRATCH_OBJECT AS scratch_object, "
                "EVENT_TYPE AS event_kind, ATTEMPT_ID AS attempt_id, TASK_RUN_ID AS task_run_id, "
                "ERROR_MESSAGE AS error_message FROM AUD_SCRATCH_LEFTOVERS ORDER BY "
                "SCRATCH_LEFTOVER_ID"
            )
        ).all()
    assert len(rows) >= 1
    leftover = rows[0]
    assert leftover.event_kind == ScratchEventKind.LEFT_BEHIND
    assert "etl_stage_" in leftover.scratch_object
    assert leftover.attempt_id is not None
    assert leftover.task_run_id is not None
    assert "warehouse drop permission denied" in leftover.error_message
    assert any(
        leftover.scratch_object in rec.getMessage()
        and "warehouse drop permission denied" in rec.getMessage()
        for rec in caplog.records
    )

    warehouse = build_warehouse_engine(config)
    try:
        with warehouse.connect() as conn:
            tables = {
                str(r[0]).lower()
                for r in conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables WHERE table_schema='main'"
                    )
                )
            }
        assert leftover.scratch_object.rsplit(".", 1)[-1].lower() in tables

        # If the leftover still cannot be dropped on the next attempt, fail naming the object.
        with monkeypatch.context() as patch:
            patch.setattr(Connection, "execute", failing_scratch_drop)
            with pytest.raises(HandlerError) as exc_info:
                _run_task(
                    engine_db, config, pipeline, task, "SELECT 3 AS id", SqlAction.APPEND_TABLE
                )
        message = str(exc_info.value)
        assert leftover.scratch_object in message
        assert "warehouse drop permission denied" in message
        assert "drop" in message.lower()
        with warehouse.connect() as conn:
            assert sorted(r[0] for r in conn.execute(text("SELECT id FROM main.daily")).all()) == [
                1,
                2,
            ]

        # Once warehouse drops work again, the next attempt drops the leftover before its own work.
        fail_drops = False
        attempt_3, _, result_3 = _run_task(
            engine_db, config, pipeline, task, "SELECT 3 AS id", SqlAction.APPEND_TABLE
        )
        assert result_3.insert_count == 1
        with warehouse.connect() as conn:
            tables_after = {
                str(r[0]).lower()
                for r in conn.execute(
                    text(
                        "SELECT table_name FROM information_schema.tables WHERE table_schema='main'"
                    )
                )
            }
            assert leftover.scratch_object.rsplit(".", 1)[-1].lower() not in tables_after
            assert sorted(r[0] for r in conn.execute(text("SELECT id FROM main.daily")).all()) == [
                1,
                2,
                3,
            ]

        with engine_db.engine.connect() as conn:
            events = conn.execute(
                text(
                    "SELECT SCRATCH_OBJECT AS scratch_object, EVENT_TYPE AS event_kind, "
                    "ATTEMPT_ID AS attempt_id FROM AUD_SCRATCH_LEFTOVERS ORDER BY "
                    "SCRATCH_LEFTOVER_ID"
                )
            ).all()
            with selected_project(1):
                from etl_craft.engine.scratch_leftovers import pending

                assert pending(conn, project_id=1, target_object=leftover.target_object) == ()
        assert [(e.scratch_object, e.event_kind) for e in events] == [
            (leftover.scratch_object, ScratchEventKind.LEFT_BEHIND),
            (leftover.scratch_object, ScratchEventKind.DROPPED),
        ]
        assert events[1].attempt_id == attempt_3
    finally:
        warehouse.dispose()
