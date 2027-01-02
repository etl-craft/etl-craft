"""Atomic script landing replacement on real warehouses."""

from contextlib import nullcontext
from dataclasses import replace

import pytest
from sqlalchemy import text

from etl_craft.core.errors import PermanentError
from etl_craft.handlers.python_scripts import script_task
from etl_craft.handlers.registry import task_store
from etl_craft.warehouse.connection import warehouse_task
from fixtures.landing import cli_writer, landing_task, run_writer
from fixtures.metadata import add_source_column
from fixtures.protection_agent import recovery_agent
from fixtures.scd_protection import use_postgres_engine
from fixtures.sql_warehouse import warehouses

# One item is refused, one fails once and is retried, and one is good; they run in this order.
ITEMS_AFTER_A_FAILURE = """from etl_craft.scripting import (
    PermanentError,
    ScriptResult,
    TransientError,
)

tried = []


def run(task):
    def load(key):
        tried.append(key)

        def rows():
            if key == "refused":
                raise PermanentError("refused: the record is not valid")
            if key == "flaky" and tried.count(key) == 1:
                raise TransientError("flaky: the source dropped the connection")
            yield {"id": len(tried), "name": key}

        return ScriptResult(task.replace_landing(rows(), item_key=key))

    return task.fan_out(["refused", "flaky", "good"], load, max_items=3, max_parallel=1, retries=1)
"""


def test_landing_replaces_its_batch_and_casts_declared_columns(sql_world):
    w = sql_world
    w.setup(
        "landing",
        "SELECT CAST(NULL AS BIGINT) AS id, CAST(NULL AS VARCHAR(100)) AS name WHERE 1=0",
        "APPEND_TABLE",
    )
    context = replace(
        w.task("loader", TARGET_OBJECT=w.name("landing"), SCRIPT_KIND="INGESTION"), handler="PYTHON"
    )
    with w.engine_db.begin() as conn:
        conn.execute(
            text("UPDATE CFG_TASKS SET TASK_TYPE='PYTHON' WHERE TASK_ID=:id"),
            {"id": w.tasks["loader"]},
        )
        add_source_column(conn, w.name("landing"), "id", "BIGINT", 1)
        add_source_column(conn, w.name("landing"), "name", "VARCHAR(100)", 2)
    task = script_task(context, task_store(context, w.engine_db), None, {})
    assert (
        task.replace_landing(iter([{"id": "1", "name": "first'\\"}, {"id": 2, "name": "é"}])) == 2
    )
    assert w.rows(f"SELECT id,name FROM {w.name('landing')} ORDER BY id") == [
        (1, "first'\\"),
        (2, "é"),
    ]
    assert task.replace_landing(iter([{"id": 3, "name": "replacement"}])) == 1
    assert task.replace_landing(iter([{"id": 3, "name": "replacement"}])) == 1
    assert w.rows(f"SELECT id,name FROM {w.name('landing')}") == [(3, "replacement")]
    assert task.replace_landing(iter(())) == 0
    assert w.rows(f"SELECT id FROM {w.name('landing')}") == []


@pytest.mark.parametrize("execution", ["local", "agent"])
@warehouses("postgres")
def test_a_script_lands_its_next_batch_after_one_is_refused(sql_world, request, execution):
    w = sql_world
    if execution == "agent":
        use_postgres_engine(w, request)
    task, _ = landing_task(w)

    def refused():
        raise PermanentError("the first file is refused")
        yield

    # The setup task's attempt stands in: the test's agent claims warehouse work only.
    holder = (
        recovery_agent(w, "setup_landing")
        if execution == "agent"
        else nullcontext((task._locks, []))
    )
    with holder as (locks, _), warehouse_task():
        task = replace(task, _locks=locks)
        with pytest.raises(PermanentError, match="the first file is refused"):
            task.replace_landing(refused())
        assert task.replace_landing(iter([{"id": 1, "name": "second file"}])) == 1
    assert w.rows(f"SELECT id,name FROM {w.name('landing')}") == [(1, "second file")]


@warehouses("postgres")
def test_a_failed_item_leaves_its_retry_and_the_next_item_a_live_connection(sql_world, monkeypatch):
    w = sql_world
    monkeypatch.setenv("ETL_CRAFT_TEST_PRIVACY_SECRET", "landing-test-only")
    project, token = cli_writer(w)
    (project.config.python_scripts_dir / "load.py").write_text(ITEMS_AFTER_A_FAILURE)
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token)
    try:
        code, output = run_writer(w, project, "deploy", timeout=90)
        assert code == 0, output
        code, output = run_writer(
            w, project, "run", "--reason", "items after a failure", "--pipeline-code", "P"
        )
        assert code != 0, output
        with w.engine_db.connect() as conn:
            ended = conn.execute(
                text(
                    "SELECT ITEM_KEY AS item_key, STATUS AS status, ERROR_MESSAGE AS error_message "
                    "FROM AUD_TASK_ITEMS WHERE STATUS IN ('SUCCESS','FAILED') "
                    "AND ITEM_KEY IN ('refused','flaky','good') ORDER BY TASK_ITEM_ID"
                )
            ).all()
        assert [(row.item_key, row.status, row.error_message) for row in ended] == [
            ("refused", "FAILED", "PermanentError: refused: the record is not valid"),
            ("flaky", "FAILED", "TransientError: flaky: the source dropped the connection"),
            ("flaky", "SUCCESS", None),
            ("good", "SUCCESS", None),
        ], output
        landed = w.rows(f"SELECT ec_item_key,name FROM {w.name('landing')} ORDER BY ec_item_key")
        assert landed == [("flaky", "flaky"), ("good", "good")]
    finally:
        for command in reversed(project.processes):
            command.close()
