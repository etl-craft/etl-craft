"""Cloning the Engine DB tables into each warehouse, by hand and at the end of a run."""

import json
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from etl_craft.config import CloningConfig
from etl_craft.core.actor import current_actor
from etl_craft.core.counts import Counts
from etl_craft.core.enums import CloningScope, FailureClass
from etl_craft.core.errors import CloningError, ConfigurationError
from etl_craft.core.failures import Failure
from etl_craft.dialects.warehouse.metadata import same_type
from etl_craft.engine import transitions
from etl_craft.services.cloning import clone, run_hooks
from etl_craft.warehouse.connection import warehouse_dialect
from fixtures.metadata import add_pipeline, add_task, finalize_pipeline
from fixtures.sql_warehouse import warehouses


def cloning(world, scope=CloningScope.ALL):
    return replace(world.config, cloning=CloningConfig(enabled=True, scope=scope))


def engine_tables(world, prefixes=("CFG_", "AUD_", "SYS_")):
    with world.engine_db.connect() as conn:
        names = conn.execute(text("SELECT name FROM sqlite_master WHERE type = 'table'")).scalars()
        return sorted(
            n.upper()
            for n in names
            if n.upper().startswith(prefixes)
            and n.upper() not in {"CFG_API_TOKENS", "SYS_CLONE_TABLES", "SYS_CLONE_CHANGES"}
        )


def count(world, table):
    return world.rows(f"SELECT COUNT(*) FROM {world.name(table)}")[0][0]


def test_every_table_is_mirrored_and_replaced_on_the_next_clone(sql_world):
    world = sql_world
    with world.engine_db.begin() as conn:
        add_task(conn, world.pipeline_id, "load", SQL_ACTION="CREATE_TABLE")
        conn.execute(
            text(
                "INSERT INTO CFG_ACCOUNTS (ACCOUNT_NAME, ACCOUNT_TYPE, ACCOUNT_ROLE, "
                "PASSWORD_HASH) "
                "VALUES ('person', 'USER', 'VIEWER', 'scrypt:private')"
            )
        )
        conn.execute(
            text("UPDATE CFG_PIPELINES SET PIPELINE_PARAMETERS = :p, SLA_HOURS = 1.5"),
            {"p": json.dumps({"RETRIES": 2, "TAGS": ["sales"]})},
        )
    config = cloning(world)
    first = clone(world.engine_db, config)
    assert [t.table for t in first] == engine_tables(world)
    assert "CFG_API_TOKENS" not in {t.table for t in first}
    assert "password_hash" not in world.columns("CFG_ACCOUNTS")
    assert "password_hash" not in world.columns("AUD_CFG_ACCOUNTS_HISTORY")
    assert count(world, "CFG_ACCOUNTS") == 1
    assert all(t.created for t in first)
    assert {t.mirror for t in first} == {world.name(t.table) for t in first}
    assert {t.table: t.rows for t in first}["CFG_TASK_PARAMETERS"] == 1
    params, sla, created = world.rows(
        f"SELECT PIPELINE_PARAMETERS, SLA_HOURS, CREATED_AT FROM {world.name('CFG_PIPELINES')}"
    )[0]
    assert json.loads(params) == {"RETRIES": 2, "TAGS": ["sales"]}
    assert float(sla) == 1.5
    assert created is not None
    assert count(world, "AUD_PIPELINE_RUNS") == 1

    with world.engine_db.begin() as conn:
        add_pipeline(conn, "Q")
    second = {t.table: t for t in clone(world.engine_db, config)}
    assert not any(t.created for t in second.values())
    assert second["CFG_PIPELINES"].rows == 2
    assert count(world, "CFG_PIPELINES") == 2


def test_a_mirror_gains_new_columns_and_keeps_old_ones(sql_world):
    world = sql_world
    world.execute(
        f"CREATE TABLE {world.name('CFG_PIPELINES')} (PIPELINE_ID BIGINT, RETIRED BIGINT)"
    )
    world.execute(f"INSERT INTO {world.name('CFG_PIPELINES')} VALUES (99, 1)")
    tables = {t.table: t for t in clone(world.engine_db, cloning(world, CloningScope.CFG))}
    pipelines = tables["CFG_PIPELINES"]
    assert not pipelines.created
    assert pipelines.added[:2] == ("PIPELINE_CODE", "PIPELINE_NAME")
    assert "PIPELINE_ID" not in pipelines.added
    columns = world.columns("CFG_PIPELINES")
    assert columns[:2] == ["pipeline_id", "retired"] and "pipeline_code" in columns
    assert world.rows(f"SELECT PIPELINE_CODE, RETIRED FROM {world.name('CFG_PIPELINES')}") == [
        ("P", None)
    ]
    again = {t.table: t for t in clone(world.engine_db, cloning(world, CloningScope.CFG))}
    assert again["CFG_PIPELINES"].added == ()
    assert set(tables) == set(engine_tables(world, ("CFG_",)))
    assert not any(name.startswith(("aud_", "sys_")) for name in world.tables())


def test_only_the_named_tables_are_copied(sql_world):
    world = sql_world
    named = ("AUD_PIPELINE_RUNS", "CFG_PIPELINES")
    config = replace(world.config, cloning=CloningConfig(True, CloningScope.ALL, tables=named))
    before = set(world.tables())
    assert [t.table for t in clone(world.engine_db, config)] == list(named)
    assert set(world.tables()) - before == {"aud_pipeline_runs", "cfg_pipelines"}
    # A longer list adds copies; the ones already there stay incremental.
    wider = replace(config.cloning, tables=(*named, "AUD_TASK_RUNS"))
    again = {t.table: t.created for t in clone(world.engine_db, replace(config, cloning=wider))}
    assert again == {
        "AUD_PIPELINE_RUNS": False,
        "AUD_TASK_RUNS": True,
        "CFG_PIPELINES": False,
    }


def test_the_declared_type_of_a_copied_timestamp_is_no_drift(sql_world):
    world = sql_world
    named = CloningConfig(True, CloningScope.ALL, tables=("CFG_PIPELINES",))
    clone(world.engine_db, replace(world.config, cloning=named))
    dialect = warehouse_dialect(world.config)
    with world.warehouse.connect() as conn:
        copied = dialect.full_column_types(conn, world.name("CFG_PIPELINES"))["created_at"]
    declared = dialect.evolution_column_type("TIMESTAMP(6) WITH TIME ZONE")
    assert same_type(declared, copied, dialect.sqlglot_dialect)


@warehouses("duckdb")
@pytest.mark.parametrize("name", ["AUD_TASK_RUNSS", "CFG_API_TOKENS", "SYS_CLONE_TABLES"])
def test_a_named_table_that_cloning_does_not_copy_is_refused(sql_world, name):
    named = CloningConfig(True, CloningScope.ALL, tables=("CFG_PIPELINES", name))
    message = f"names {name}, which cloning does not copy; .*craft-connector.yml"
    with pytest.raises(ConfigurationError, match=message):
        clone(sql_world.engine_db, replace(sql_world.config, cloning=named))
    assert "cfg_pipelines" not in sql_world.tables()


def test_no_clone_runs_when_a_run_ends(sql_world):
    world = sql_world
    config = cloning(world, CloningScope.AUD)
    ended = finalize_pipeline(
        world.engine_db, config, "P", hooks=run_hooks(config, world.engine_db)
    )
    assert ended.status == "SUCCESS"
    assert "aud_pipeline_runs" not in world.tables()


def test_a_failed_clone_names_the_table_and_leaves_the_run_as_it_ended(sql_world, caplog):
    world = sql_world
    profile = replace(world.config.warehouse, schema="t_missing_schema")
    config = replace(cloning(world), warehouse=profile)
    # DuckDB over Iceberg finds the schema missing as it connects; the others at the first table.
    with pytest.raises((CloningError, ConfigurationError), match="t_missing_schema"):
        clone(world.engine_db, config)
    with caplog.at_level(logging.ERROR, logger="etl_craft"):
        ended = finalize_pipeline(
            world.engine_db, config, "P", hooks=run_hooks(config, world.engine_db)
        )
    assert ended.status == "SUCCESS"
    assert "the on_finalized hook failed" not in caplog.text


def test_attempt_retryability_is_cloned_as_its_flag(sql_world):
    world = sql_world
    with world.engine_db.begin() as conn:
        task = add_task(conn, world.pipeline_id, "typed_attempt")
        summary = transitions.find_or_create_task_run(conn, task, world.pipeline_run_id).task_run_id
        for kind in (FailureClass.PERMANENT, FailureClass.TRANSIENT):
            attempt = transitions.queue_attempt(conn, summary, current_actor())
            transitions.claim_attempt(
                conn,
                attempt,
                current_actor(),
                owner="typed-agent",
                lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
            )
            transitions.record_attempt_failure(conn, attempt, Failure(kind, "HandlerError"))
            transitions.finish_attempt(
                conn,
                attempt,
                "FAILED",
                current_actor(),
                owner="typed-agent",
                counts=Counts(duplicate_count=0 if kind == FailureClass.TRANSIENT else None),
            )
    clone(world.engine_db, cloning(world, CloningScope.AUD))
    assert world.rows(
        "SELECT attempt_number, retryable_flag, duplicate_count "
        f"FROM {world.name('AUD_TASK_ATTEMPTS')} ORDER BY attempt_number"
    ) == [(1, "N", None), (2, "Y", 0)]

    # The Data Metrics view reads the task summary, not the sum of its attempts.
    assert world.rows(
        f"SELECT duplicate_count FROM {world.name('AUD_TASK_RUNS')} WHERE task_run_id={summary}"
    ) == [(0,)]


def test_team_configuration_is_not_read_or_mirrored(sql_world):
    world = sql_world
    with world.engine_db.begin() as conn:
        conn.execute(text("CREATE TABLE CFG_TEAM (PASSWORD_HASH VARCHAR)"))
        conn.execute(text("INSERT INTO CFG_TEAM VALUES ('team-owned')"))
    copied = clone(world.engine_db, cloning(world, CloningScope.CFG))
    assert "CFG_TEAM" not in {table.table for table in copied}
    assert "cfg_team" not in world.tables()
    assert "CFG_PIPELINES" in {table.table for table in copied}


def test_clone_refuses_to_truncate_an_archive_table(sql_world):
    world = sql_world
    world.execute(f"CREATE TABLE {world.name('AUD_ACTIONS')} (EC_ARCHIVE_ENGINE_ID VARCHAR)")
    world.execute(f"INSERT INTO {world.name('AUD_ACTIONS')} VALUES ('original')")
    with pytest.raises(CloningError, match="immutable archive table"):
        clone(world.engine_db, cloning(world, CloningScope.AUD))
    assert world.rows(f"SELECT EC_ARCHIVE_ENGINE_ID FROM {world.name('AUD_ACTIONS')}") == [
        ("original",)
    ]


def test_clones_hide_team_named_sensitive_parameters_in_rows_history_and_snapshots(sql_world):
    from fixtures.metadata import start_run

    world = sql_world
    inputs = json.dumps({"vendor_secret": "inner-hidden-1", "days": 3})
    with world.engine_db.begin() as conn:
        other = add_pipeline(conn, "SECRETIVE")
        add_task(
            conn,
            other,
            "script",
            handler="PYTHON",
            SCRIPT_FILE="python_scripts/s.py",
            api_token="clone-hidden-token-1",
            INPUT_PARAMS=inputs,
        )
        add_task(conn, other, "merge", SQL_ACTION="SCD1_MERGE", MERGE_KEY="customer_id")
        conn.execute(
            text(
                "UPDATE CFG_TASK_PARAMETERS SET PARAMETER_VALUE='clone-hidden-token-2' "
                "WHERE PARAMETER_NAME='api_token'"
            )
        )
        start_run(conn, other)
    clone(world.engine_db, cloning(world))
    mirrored = dict(
        world.rows(
            f"SELECT PARAMETER_NAME, PARAMETER_VALUE FROM {world.name('CFG_TASK_PARAMETERS')}"
        )
    )
    assert mirrored["api_token"] == "[REDACTED]"
    assert mirrored["MERGE_KEY"] == "customer_id"
    assert json.loads(mirrored["INPUT_PARAMS"]) == {"vendor_secret": "[REDACTED]", "days": 3}
    history = world.rows(
        f"SELECT PARAMETER_VALUE FROM {world.name('AUD_CFG_TASK_PARAMETERS_HISTORY')} "
        "WHERE PARAMETER_NAME='api_token'"
    )
    assert history and {value for (value,) in history} == {"[REDACTED]"}
    snapshots = " ".join(
        str(value)
        for (value,) in world.rows(
            f"SELECT METADATA_SNAPSHOT FROM {world.name('AUD_PIPELINE_RUNS')}"
        )
    )
    assert "clone-hidden-token" not in snapshots and "inner-hidden-1" not in snapshots
    assert "customer_id" in snapshots
