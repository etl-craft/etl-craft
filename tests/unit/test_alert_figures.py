"""Alert figures: what the source run moved, with absent counts kept apart from zero."""

from datetime import UTC, datetime, timedelta

import pytest

from etl_craft.engine.alert_figures import TASK_ROWS, figures
from etl_craft.engine.repository.runs import TaskStatus

pytestmark = pytest.mark.unit

START = datetime(2026, 11, 29, 2, tzinfo=UTC)


def task(code, status, handler="SQL", **counts):
    return TaskStatus(1, code, handler, status, None, 1, start_date=START,
                      end_date=START + timedelta(seconds=90), **counts)  # fmt: skip


def test_absent_counts_read_not_recorded_and_zero_reads_zero():
    run = figures(
        [task("load", "SUCCESS", source_count=1200, reject_count=0), task("ping", "SUCCESS")],
        START,
        START + timedelta(minutes=2, seconds=5),
        START,
    )
    assert run.tokens() == {
        "duration": "2m 05s",
        "tasks_succeeded": "2",
        "tasks_failed": "0",
        "tasks_skipped": "0",
        "rows_read": "1,200",
        "rows_written": "not recorded",
        "rows_rejected": "0",
    }
    assert run.document()["rows"] == {"read": 1200, "written": None, "rejected": 0}


def test_failed_then_rejecting_tasks_come_first_and_alert_tasks_are_left_out():
    rows = [
        task("a_ok", "SUCCESS"),
        task("b_rejects", "SUCCESS", reject_count=3),
        task("c_failed", "FAILED"),
        task("notify", "SUCCESS", handler="ALERT"),
    ]
    run = figures(rows, START, None, START + timedelta(hours=1))
    assert [entry["code"] for entry in run.tasks] == ["c_failed", "b_rejects", "a_ok"]
    assert run.tasks[0]["duration"] == "1m 30s" and run.tasks[0]["rows_rejected"] is None
    assert run.tokens()["duration"] == "1h 00m"
    assert (run.succeeded, run.failed) == (2, 1)


def test_a_large_run_lists_fifty_tasks_and_counts_the_rest():
    run = figures([task(f"t{n:03d}", "SUCCESS") for n in range(TASK_ROWS + 7)], START, None, START)
    assert len(run.tasks) == TASK_ROWS and run.tasks_more == 7


def test_a_run_without_a_start_has_no_duration():
    assert figures([], None, None, START).tokens()["duration"] == "not recorded"


def test_alert_message_includes_load_rule_counts_in_default_body_only_when_present():
    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from etl_craft.core.environment import Environment
    from etl_craft.core.load_rules import LoadRuleCount
    from etl_craft.handlers.alert_message import (
        TOKENS,
        Handoff,
        compose,
        format_load_rule_counts,
    )

    assert "load_rule_counts" in TOKENS
    handoff = Handoff(Environment("PROD", "prod"), None, None, None, None)
    base = {
        "trigger": "SUCCESS",
        "status": "SUCCESS",
        "pipeline_id": "1",
        "pipeline_run_id": "42",
        "task_run_id": "7",
        "pipeline_code": "SALES",
        "task_code": "notify",
        "error_message": "",
        "condition": "",
        "duration": "3s",
        "tasks_succeeded": "1",
        "tasks_failed": "0",
        "tasks_skipped": "0",
        "rows_read": "10",
        "rows_written": "9",
        "rows_rejected": "1",
    }
    # No counts -> default body has no "Load rules:" line
    msg_none = compose({}, {**base, "load_rule_counts": ""}, handoff)
    assert "Load rules:" not in msg_none.body

    # Counts present -> default body includes formatted summary with exact commas
    formatted = format_load_rule_counts(
        [
            (
                "load_orders",
                LoadRuleCount("order_date", LoadProblem.BAD_DATE, LoadAction.REJECT, 1234),
            ),
            ("load_orders", LoadRuleCount("city", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, 5)),
        ]
    )
    assert "1,234" in formatted and "TRIM" in formatted
    msg_with = compose({}, {**base, "load_rule_counts": formatted}, handoff)
    assert f"Load rules: {formatted}" in msg_with.body

    # Custom ALERT_BODY substitutes $$load_rule_counts
    custom = compose(
        {"ALERT_BODY": "Summary: $$load_rule_counts"},
        {**base, "load_rule_counts": formatted},
        handoff,
    )
    assert custom.body == f"Summary: {formatted}"
