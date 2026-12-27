"""Shared project history for purge and archive contract tests."""

import sys
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from etl_craft.config.model import Retention
from etl_craft.core.actor import SYSTEM_ACTOR
from etl_craft.core.enums import ApiRole, RunStatus
from etl_craft.engine.complete_runs import last_complete_run
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.services.operations import OperationContext
from etl_craft.services.retention import retaining
from fixtures.metadata import add_pipeline, add_task, insert, pipeline_project_id, upstream_run

OLD = datetime(2000, 1, 1, tzinfo=UTC)
FUTURE = datetime(2100, 1, 1, tzinfo=UTC)


@pytest.fixture
def scene(engine_db, tmp_path):
    db = engine_db
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "retention")
        task = add_task(conn, pipeline, "load", handler="PYTHON")
        run, tasks = upstream_run(conn, pipeline, {task: (RunStatus.SUCCESS,)})
        attempt = insert(
            conn,
            "INSERT INTO AUD_TASK_ATTEMPTS "
            "(TASK_RUN_ID,ATTEMPT_NUMBER,STATUS,STARTED_AT,ENDED_AT) "
            "VALUES (:task,1,'SUCCESS',:old,:old)",
            "ATTEMPT_ID",
            task=tasks[task],
            old=OLD,
        )
    with retaining(), db.engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_PIPELINES_RUN_LOG SET END_DATE=:old WHERE PIPELINE_RUN_ID=:run"),
            {"old": OLD, "run": run},
        )
    config = replace(db.config, retention=Retention(run_history_days=90), log_dir=tmp_path / "logs")
    ctx = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    return ctx, pipeline, task, run, tasks[task], attempt


def old_runs_of_a_reader(ctx, pipeline):
    """Add a task that reads every run since its last complete one, with old runs to purge.

    It succeeded in the run that is returned with it. A standing pause supplied its SUCCESS in
    the next one, and the last one failed.
    """
    params = {"SQL_ACTION": "APPEND_TABLE", "PIPELINE_RUN_ID_FILTER": "SINCE_LAST_SUCCESS"}
    with ctx.engine.begin() as conn:
        task = add_task(conn, pipeline, "publish", "SQL", **params)
        complete, _ = upstream_run(conn, pipeline, {task: ("SUCCESS",)})
        paused, _ = upstream_run(conn, pipeline, {task: ("SUCCESS",)})
        conn.execute(
            text(
                "INSERT INTO AUD_RUN_INTERVENTIONS (PIPELINE_ID,PIPELINE_RUN_ID,TASK_ID,ACTION,"
                "TO_STATUS,REASON,REQUESTED_BY,REQUESTED_AT) VALUES (:pipeline,:run,:task,"
                "'PAUSE_APPLIED','SUCCESS','maintenance','system',:old)"
            ),
            {"pipeline": pipeline, "run": paused, "task": task, "old": OLD},
        )
        upstream_run(conn, pipeline, {task: ("FAILED",)}, "FAILED")
    with retaining(), ctx.engine.begin() as conn:
        conn.execute(text("UPDATE AUD_PIPELINES_RUN_LOG SET END_DATE=:old"), {"old": OLD})
    return task, complete


def reads_on_from(ctx, pipeline, task):
    """Return the run after which the next run of the task starts to read."""
    with ctx.engine.connect() as conn, selected_project(pipeline_project_id(conn, pipeline)):
        return last_complete_run(conn, pipeline, task, sys.maxsize)


def count(ctx, table):
    with ctx.engine.connect() as conn:
        return conn.execute(text(f"SELECT COUNT(*) AS count FROM {table}")).scalar_one()
