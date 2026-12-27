"""Whole runs of a pipeline that reads every run since the last successful one."""

import pytest
from sqlalchemy import text

from etl_craft.handlers.resources import LocalLocker
from etl_craft.warehouse.connection import open_warehouse
from fixtures.metadata import add_dependency, add_pipeline, add_source_column, add_task

pytestmark = pytest.mark.harness

FILTER = "$$pipeline_run_id_filter"
SINCE = {"PIPELINE_RUN_ID_FILTER": "SINCE_LAST_SUCCESS"}


def test_the_next_run_publishes_what_a_failed_run_merged(cli_project):
    project = cli_project
    # Each Engine DB covers one way to commit positions, which keeps this to six whole runs.
    positions = "RUN" if project.engine.dialect.name == "postgresql" else "TASK"

    def warehouse(sql):
        locker = LocalLocker(project.engine, project.config)
        with open_warehouse(project.config, locker) as db, db.begin() as conn:
            result = conn.execute(text(sql))
            return [tuple(row) for row in result] if result.returns_rows else []

    def run():
        """Run the pipeline; return its exit code, what it landed and everything published."""
        code, output = project.run(
            "run", "--pipeline-code", "SALES", "--reason", "read the next orders"
        )
        landed = "SELECT id FROM main.landed WHERE pipeline_run_id = (SELECT max(pipeline_run_id) "
        return (
            "SUCCESS" if code == 0 else output,
            sorted(row[0] for row in warehouse(f"{landed} FROM main.landed)")),
            sorted(row[0] for row in warehouse("SELECT id FROM main.published")),
        )

    warehouse("CREATE TABLE orders (id INTEGER, name VARCHAR)")
    warehouse("INSERT INTO orders VALUES (1, 'Ann'), (2, 'Bob')")
    warehouse("CREATE TABLE control AS SELECT 'not a number' AS value")
    with project.engine.begin() as conn:
        pipeline = add_pipeline(conn, "SALES", refresh_type="INCREMENTAL")
        conn.execute(
            text("UPDATE CFG_PIPELINES SET COMMIT_POSITIONS=:mode WHERE PIPELINE_ID=:pipeline"),
            {"mode": positions, "pipeline": pipeline},
        )
        previous = []
        for table in ("landed", "people", "published"):
            for position, column in enumerate((("id", "INTEGER"), ("name", "VARCHAR")), 1):
                add_source_column(conn, f"main.{table}", *column, position)
            setup = {"SQL_ACTION": "SETUP_TABLE", "TARGET_OBJECT": f"main.{table}"}
            previous.append(add_task(conn, pipeline, f"setup_{table}", **setup))
        for code, action, target, params in (
            (
                "land",
                "APPEND_TABLE",
                "main.landed",
                {
                    "SELECT_QUERY": "SELECT id, name FROM main.orders WHERE id > $$watermark",
                    "WATERMARK_COLUMN": "id",
                    "WATERMARK_TYPE": "NUMBER",
                    "WATERMARK_START": "0",
                },
            ),
            (
                "history",
                "SCD1_MERGE",
                "main.people",
                {
                    "SELECT_QUERY": f"SELECT id, name FROM main.landed WHERE {FILTER}",
                    "MERGE_KEY": "id",
                    "MERGE_COMPARE_COLUMNS": "name",
                    "MERGE_DEDUPE_ORDER": "name",
                    **SINCE,
                },
            ),
            (
                "check_control",
                "CREATE_TABLE",
                "main.checked",
                {
                    "SELECT_QUERY": "SELECT CAST(value AS INTEGER) AS value FROM main.control",
                    "RETRIES": "0",
                },
            ),
            (
                "publish",
                "APPEND_TABLE",
                "main.published",
                {"SELECT_QUERY": f"SELECT id, name FROM main.people WHERE {FILTER}", **SINCE},
            ),
        ):
            task = add_task(conn, pipeline, code, SQL_ACTION=action, TARGET_OBJECT=target, **params)
            for earlier in previous:
                add_dependency(conn, pipeline, task, earlier)
            previous = [task]
    code, output = project.run("deploy")
    assert code == 0, output

    outcome, landed, published = run()
    assert "check_control" in outcome and (landed, published) == ([1, 2], [])
    warehouse("UPDATE control SET value = '1'")
    warehouse("INSERT INTO orders VALUES (3, 'Cid')")
    expected = ("SUCCESS", [1, 2, 3] if positions == "RUN" else [3], [1, 2, 3])
    assert run() == expected
    # Nothing is new now: an append would show a row that is published a second time.
    assert run() == expected
