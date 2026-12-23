"""Validated and executed common task parameters report task, parameter, value and remedy."""

from __future__ import annotations

import logging

import pytest
from sqlalchemy import text

from etl_craft.core.actor import current_actor
from etl_craft.core.enums import ActionName, ApiRole, Handler, RunStatus, SqlAction
from etl_craft.execution.pipeline import run_pipeline
from etl_craft.services.operations.context import OperationContext
from fixtures.actions import act
from fixtures.metadata import add_pipeline, add_task
from integration.execution.test_pipeline import config as config


@pytest.mark.parametrize(
    ("param_name", "bad_value", "expected_fragment"),
    [
        ("RETRIES", "-1", "must not be negative"),
        ("RETRY_DELAY_SECONDS", "abc", "not a whole number"),
        ("RETRY_BACKOFF", "0.5", "below minimum 1"),
        ("RETRY_ON", "BOGUS", "TRANSIENT"),
        ("TASK_TIMEOUT_SECONDS", "-5", "must not be negative"),
        ("FAIL_PIPELINE_IF_FAILED", "MAYBE", "expected Y or N"),
        ("FAIL_PIPELINE_IF_NOT_RUN", "", "expected Y or N"),
    ],
)
def test_validate_reports_task_parameter_value_expected_and_remedy(
    engine_db, config, param_name, bad_value, expected_fragment
):
    with engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        add_task(
            conn,
            pipeline,
            "bad_task",
            Handler.SQL,
            SQL_ACTION=SqlAction.CREATE_TABLE,
            TARGET_OBJECT="main.out",
            SELECT_QUERY="SELECT 1 AS id",
            **{param_name: bad_value},
        )
    ctx = OperationContext(engine_db.engine, config, current_actor(), role=ApiRole.ADMIN)
    report = act(ctx, ActionName.VALIDATE)
    assert report.failed
    messages = [f.message for f in report.findings if f.status == "FAIL"]
    assert any(
        "P.bad_task" in msg
        and param_name in msg
        and expected_fragment in msg
        and "task_parameters.csv" in msg
        for msg in messages
    ), messages


def test_run_refuses_bad_timeout_parameter_before_executing_task(engine_db, config, caplog):
    with engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        add_task(
            conn,
            pipeline,
            "bad_timeout",
            Handler.SQL,
            SQL_ACTION=SqlAction.CREATE_TABLE,
            TARGET_OBJECT="main.out",
            SELECT_QUERY="SELECT 1 AS id",
            TASK_TIMEOUT_SECONDS="-3",
        )
    with caplog.at_level(logging.ERROR, logger="etl_craft.execution.scheduler"):
        outcome = run_pipeline(engine_db.engine, config, "P")
    assert outcome.status == RunStatus.FAILED
    with engine_db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS")).scalar_one() == 0
    assert any(
        "TASK_TIMEOUT_SECONDS" in rec.getMessage()
        and "must not be negative" in rec.getMessage()
        and "task_parameters.csv" in rec.getMessage()
        for rec in caplog.records
    )
