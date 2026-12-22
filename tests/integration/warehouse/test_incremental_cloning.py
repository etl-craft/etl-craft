"""Incremental mirrors equal retained source rows with bounded changed-row copy volume."""

import json
import logging
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from etl_craft.core.actor import purpose
from etl_craft.core.errors import CloningError, ConfigurationError, InjectedFaultError
from etl_craft.dialects.engine import postgres
from etl_craft.engine import cloning as checkpoints
from etl_craft.engine.cloning import CloneState
from etl_craft.engine.migrations import apply_pending_migrations
from etl_craft.engine.schema import init_db
from etl_craft.services.cloning import clone
from fixtures.cancellation import wait_for
from fixtures.cloning import configured, insert_pause, only_table
from fixtures.metadata import add_pipeline
from fixtures.races import paused_after
from fixtures.released_schema import install
from fixtures.sql_warehouse import warehouses

TABLE = "AUD_PIPELINE_PAUSES"


@pytest.fixture
def postgres_clone(sql_world, postgres_database, monkeypatch):
    only_table(monkeypatch, TABLE)
    return postgres_database, replace(configured(sql_world), engine=postgres_database.config.engine)


def clone_initialized(conn):
    return conn.execute(
        text("SELECT INITIALIZED AS initialized FROM AUD_CLONE_STATE WHERE TABLE_NAME=:table"),
        {"table": TABLE},
    ).scalar_one()


@warehouses("postgres")
def test_first_clone_includes_rows_from_a_writer_already_in_flight(sql_world, postgres_clone):
    db, config = postgres_clone
    init_db(db.engine)
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")

    def source_lock_waiting_or_baseline_finished():
        with db.engine.connect() as conn:
            waiting = conn.execute(
                text(
                    "SELECT EXISTS (SELECT FROM pg_locks WHERE locktype='relation' "
                    "AND relation=to_regclass(:table) AND mode='ShareLock' "
                    "AND NOT granted) AS waiting"
                ),
                {"table": TABLE.lower()},
            ).scalar_one()
            return waiting or clone_initialized(conn)

    with db.engine.connect() as writer:
        transaction = writer.begin()
        insert_pause(writer, pipeline, "written before registration")
        with paused_after(
            lambda: clone(db.engine, config),
            owner=CloneState,
            name="register",
            when=lambda state, engine: state.table_name == TABLE,
        ) as resume:
            try:
                # On the old code the baseline must finish while the row is still invisible.
                resume.set()
                wait_for(source_lock_waiting_or_baseline_finished, seconds=10)
                transaction.commit()
            finally:
                if transaction.is_active:
                    transaction.rollback()

    with sql_world.warehouse.connect() as conn:
        assert conn.execute(
            text(f"SELECT REASON AS reason FROM {sql_world.name(TABLE)}")
        ).scalars().all() == ["written before registration"]


@warehouses("postgres")
@pytest.mark.parametrize("registered", [False, True], ids=["first-copy", "recreate"])
def test_full_clone_times_out_behind_a_writer(sql_world, postgres_clone, monkeypatch, registered):
    db, config = postgres_clone
    init_db(db.engine)
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")

    if registered:
        clone(db.engine, config)
        with sql_world.warehouse.begin() as conn:
            conn.execute(text(f"DROP TABLE {sql_world.name(TABLE)}"))

    monkeypatch.setattr(postgres, "CLONE_WRITER_WAIT_MS", 100, raising=False)
    with db.engine.begin() as writer:
        insert_pause(writer, pipeline, "still uncommitted")
        with pytest.raises(CloningError, match=rf"{TABLE}.*0[.]1 s.*finish or cancel.*retry clone"):
            clone(db.engine, config)
        with db.engine.connect() as conn:
            assert clone_initialized(conn) == int(registered)

    result = clone(db.engine, config)[0]
    assert result.created and result.rows == 1


@warehouses("postgres")
def test_upgrade_rebuilds_an_initialized_postgres_mirror(
    sql_world, postgres_clone, selected_default_project, monkeypatch
):
    db, config = postgres_clone
    install(db, "0.9.0a12")
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        insert_pause(conn, pipeline, "missing from mirror")
    current_statement = checkpoints.statement

    def legacy_checkpoint(conn, name):
        if name == "clone_state":
            return text(
                "SELECT INITIALIZED AS initialized, COPIED_AT AS copied_at, "
                "NULL AS baseline_version FROM AUD_CLONE_STATE "
                "WHERE MIRROR_ID=:mirror_id AND TABLE_NAME=:table_name"
            )
        if name in {"clone_complete", "clone_touch"}:
            return text(
                "UPDATE AUD_CLONE_STATE SET INITIALIZED=1, COPIED_AT=:now "
                "WHERE MIRROR_ID=:mirror_id AND TABLE_NAME=:table_name"
            )
        return current_statement(conn, name)

    with monkeypatch.context() as legacy:
        legacy.setattr(checkpoints, "statement", legacy_checkpoint)
        assert clone(db.engine, config)[0].rows == 1
    with sql_world.warehouse.begin() as conn:
        conn.execute(text(f"TRUNCATE TABLE {sql_world.name(TABLE)}"))
    with db.engine.begin() as conn:
        insert_pause(conn, pipeline, "pending replay")
        assert clone_initialized(conn) == 1

    apply_pending_migrations(db.engine)
    with db.engine.connect() as conn:
        assert clone_initialized(conn) == 1
        assert (
            conn.execute(
                text("SELECT count(*) AS pending FROM AUD_CLONE_CHANGES WHERE TABLE_NAME=:table"),
                {"table": TABLE},
            ).scalar_one()
            == 1
        )
        source_count = conn.execute(
            text("SELECT count(*) AS source_rows FROM AUD_PIPELINE_PAUSES")
        ).scalar_one()

    assert clone(db.engine, config)[0].rows == source_count
    with db.engine.connect() as conn:
        assert (
            conn.execute(
                text(
                    "SELECT BASELINE_VERSION AS baseline_version FROM AUD_CLONE_STATE "
                    "WHERE TABLE_NAME=:table"
                ),
                {"table": TABLE},
            ).scalar_one()
            == 2
        )
    assert clone(db.engine, config)[0].rows == 1
    with sql_world.warehouse.connect() as conn:
        assert (
            conn.execute(
                text(f"SELECT count(*) AS mirror_rows FROM {sql_world.name(TABLE)}")
            ).scalar_one()
            == source_count
        )


def test_gate_waits_with_null_task_identity_are_cloned_and_removed(sql_world, monkeypatch):
    world = sql_world
    table = "AUD_GATE_WAITS"
    only_table(monkeypatch, table)
    config = configured(world)
    clone(world.engine_db, config)
    with world.engine_db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO AUD_GATE_WAITS "
                "(PIPELINE_RUN_ID,TASK_ID,FIRST_CHECK_AT,LOOKS,WAIT_KIND) "
                "VALUES (:run,NULL,CURRENT_TIMESTAMP,0,'EVENT')"
            ),
            {"run": world.pipeline_run_id},
        )
    assert clone(world.engine_db, config)[0].rows == 1
    with world.engine_db.begin() as conn:
        conn.execute(text("UPDATE AUD_GATE_WAITS SET LOOKS=1"))
    assert clone(world.engine_db, config)[0].rows == 1
    with world.warehouse.connect() as conn:
        row = conn.execute(
            text(f"SELECT TASK_ID AS task_id,LOOKS AS looks FROM {world.name(table)}")
        ).one()
        assert row.task_id is None and row.looks == 1
    with world.engine_db.begin() as conn:
        conn.execute(text("DELETE FROM AUD_GATE_WAITS"))
    assert clone(world.engine_db, config)[0].rows == 0
    with world.warehouse.connect() as conn:
        assert conn.execute(text(f"SELECT COUNT(*) FROM {world.name(table)}")).scalar_one() == 0


def test_timestamp_primary_keys_clone_incrementally(sql_world, monkeypatch):
    world = sql_world
    table = "AUD_ERASURE_SUBJECTS"
    only_table(monkeypatch, table)
    config = configured(world)
    clone(world.engine_db, config)
    with world.engine_db.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO AUD_ERASURE_SUBJECTS "
                "(PROJECT_ID,TABLE_NAME,COLUMN_NAME,SUBJECT_KEY,KEY_HMAC,REASON,"
                "CREATED_BY,CREATED_AT,KEY_CHECK) VALUES "
                "(1,'warehouse.ds.people','person','private',:digest,'request','owner',:now,:check)"
            ),
            {"digest": "a" * 64, "check": "c" * 64, "now": datetime.now(UTC)},
        )
    assert clone(world.engine_db, config)[0].rows == 1
    with world.warehouse.connect() as conn:
        assert conn.execute(text(f"SELECT COUNT(*) FROM {world.name(table)}")).scalar_one() == 1


def assert_source(world):
    with world.engine_db.connect() as conn:
        expected = (
            conn.execute(
                text(
                    "SELECT PIPELINE_PAUSE_ID AS pause_id, REASON AS reason "
                    "FROM AUD_PIPELINE_PAUSES "
                    "ORDER BY PIPELINE_PAUSE_ID"
                )
            )
            .mappings()
            .all()
        )
    with world.warehouse.connect() as conn:
        actual = (
            conn.execute(
                text(
                    "SELECT PIPELINE_PAUSE_ID AS pause_id, REASON AS reason "
                    f"FROM {world.name(TABLE)} "
                    "ORDER BY PIPELINE_PAUSE_ID"
                )
            )
            .mappings()
            .all()
        )
    assert actual == expected


def test_incremental_matches_full_after_changes_and_retention(sql_world, monkeypatch):
    world = sql_world
    only_table(monkeypatch, TABLE)
    with world.engine_db.begin() as conn:
        keys = [insert_pause(conn, world.pipeline_id, f"row {i}") for i in range(501)]
    config = configured(world)
    assert clone(world.engine_db, config)[0].rows == 501
    assert clone(world.engine_db, config)[0].rows == 0
    with world.engine_db.begin() as conn:
        conn.execute(
            text("UPDATE AUD_PIPELINE_PAUSES SET REASON=:r WHERE PIPELINE_PAUSE_ID=:p"),
            {"r": "a bound ' quote", "p": keys[0]},
        )
        insert_pause(conn, world.pipeline_id, "new")
    assert clone(world.engine_db, config)[0].rows == 2
    token = purpose.set("retention")
    try:
        with world.engine_db.begin() as conn:
            conn.execute(
                text("DELETE FROM AUD_PIPELINE_PAUSES WHERE PIPELINE_PAUSE_ID=:p"), {"p": keys[-1]}
            )
    finally:
        purpose.reset(token)
    assert clone(world.engine_db, config)[0].rows == 0
    assert_source(world)
    assert clone(world.engine_db, config)[0].rows == 0


def test_mirror_commit_without_acknowledgement_replays_idempotently(sql_world, monkeypatch):
    world = sql_world
    only_table(monkeypatch, TABLE)
    config = configured(world)
    clone(world.engine_db, config)
    with world.engine_db.begin() as conn:
        insert_pause(conn, world.pipeline_id, "pending")
    monkeypatch.setenv("ETL_CRAFT_FAULT", "clone.after_mirror_commit")
    with pytest.raises(InjectedFaultError):
        clone(world.engine_db, config)
    monkeypatch.delenv("ETL_CRAFT_FAULT")
    clone(world.engine_db, config)
    assert_source(world)
    assert clone(world.engine_db, config)[0].rows == 0


def test_warehouse_outage_keeps_changes_pending_for_recovery(sql_world, monkeypatch):
    world = sql_world
    only_table(monkeypatch, TABLE)
    config = configured(world)
    clone(world.engine_db, config)
    with world.engine_db.begin() as conn:
        insert_pause(conn, world.pipeline_id, "warehouse retry")
    unavailable = replace(
        config, warehouse=replace(config.warehouse, schema="missing_clone_schema")
    )
    with pytest.raises((CloningError, ConfigurationError), match="missing_clone_schema"):
        clone(world.engine_db, unavailable)
    assert clone(world.engine_db, config)[0].rows == 1
    assert_source(world)


def test_clone_waits_then_records_a_skip_without_touching_the_warehouse(
    sql_world, monkeypatch, caplog
):
    from contextlib import contextmanager

    from etl_craft.core.errors import LockTimeoutError
    from etl_craft.engine import locks

    world = sql_world
    waited = []

    @contextmanager
    def busy(self, engine, wait_seconds=0):
        waited.append(wait_seconds)
        raise LockTimeoutError("busy")
        yield

    monkeypatch.setattr(locks.EngineLock, "hold", busy)
    config = configured(world)
    config = replace(config, cloning=replace(config.cloning, lock_wait_seconds=2))
    with caplog.at_level(logging.WARNING):
        assert clone(world.engine_db, config) == []
    assert waited == [2]
    assert "clone skipped" in caplog.text and "next scheduled cycle will retry" in caplog.text
    with world.engine_db.connect() as conn:
        arguments = (
            conn.execute(
                text("SELECT ARGUMENTS AS arguments FROM AUD_ACTIONS WHERE COMMAND='clone'")
            )
            .scalars()
            .all()
        )
    assert any("clone skipped" in json.loads(value).get("skip", "") for value in arguments)
