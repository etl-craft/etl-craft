"""The checks ``validate`` shares with the handlers, on their own."""

from datetime import UTC, datetime

import pytest

from etl_craft.core.alerts import AlertKind
from etl_craft.core.environment import Environment
from etl_craft.core.graph import cycles
from etl_craft.engine.repository.pipelines import pipeline_parameter_problems
from etl_craft.handlers.alert_message import Failure, Handoff, compose, parameter_problems
from etl_craft.handlers.python_scripts import script_definition_problem

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("source", "problem"),
    [
        ("def run(task):\n    pass\n", None),
        ("def run():\n    pass\n", None),
        ("def run(task, extra=1, *args):\n    pass\n", None),
        ("from helpers import run\n", None),
        ("run = lambda task: None\n", None),
        ("async def run(task):\n    pass\n", "s.py: run is async"),
        (
            "def main(task):\n    pass\n",
            "SCRIPT_FILE='s.py' defines no run(task) function",
        ),
    ],
)
def test_a_script_is_read_without_running_it(tmp_path, source, problem):
    path = tmp_path / "s.py"
    path.write_text("import sys\nsys.exit(3)\n" + source, "utf-8")
    found = script_definition_problem(path, "s.py")
    assert found == problem if problem is None else found.startswith(problem)


def test_alert_settings_are_checked_against_the_channel_kind():
    assert (
        parameter_problems({"ALERT_SUBJECT": "$$pipeline_code: $$trigger"}, AlertKind.SLACK) == []
    )
    assert parameter_problems({"EMAIL_PIPELINES": "ALL"}, AlertKind.EMAIL) == []
    assert parameter_problems(
        {"ALERT_BODY": "$$x", "EMAIL_TEMPLATE": "email_templates/a.html"}, AlertKind.WEBHOOK
    ) == [
        "ALERT_BODY uses unknown token(s) $$x; the tokens are $$trigger, $$status, $$pipeline_id, "
        "$$pipeline_run_id, $$task_run_id, $$pipeline_code, $$task_code, $$error_message, "
        "$$condition, $$duration, $$tasks_succeeded, $$tasks_failed, $$tasks_skipped, $$rows_read, "
        "$$rows_written, $$rows_rejected, $$load_rule_counts",
        "EMAIL_TEMPLATE applies to EMAIL channels only; this task's channel is WEBHOOK; remove "
        "EMAIL_TEMPLATE or select an EMAIL channel",
    ]


def test_an_alert_message_fills_its_tokens_or_the_built_in_wording():
    values = {
        "trigger": "FAILURE",
        "status": "FAILED",
        "pipeline_id": "3",
        "pipeline_run_id": "41",
        "task_run_id": "90",
        "pipeline_code": "SALES",
        "task_code": "notify",
        "error_message": "load: boom",
        "duration": "2m 05s",
        "tasks_succeeded": "3",
        "tasks_failed": "1",
        "tasks_skipped": "0",
        "rows_read": "1,200",
        "rows_written": "not recorded",
        "rows_rejected": "0",
    }
    failure = Failure("load", 77, 2, "FAILED", "PERMANENT", "WarehouseError", "42P01")
    start = datetime(2026, 11, 30, 6, 0, tzinfo=UTC)
    handoff = Handoff(Environment("PROD"), failure, 2.5, "BREACHED", start)
    built_in = compose({}, values, handoff)
    assert built_in.subject == "[PRODUCTION] SALES: FAILURE · run 41"
    assert built_in.body == (
        "Run 41 of SALES ended the event FAILURE (FAILED).\n2m 05s · tasks: 3 succeeded, 1 failed, "
        "0 skipped · rows read 1,200, written not recorded, rejected 0\n"
        "Environment: PRODUCTION\n"
        "Failed: load try 2 (attempt 77, FAILED): PERMANENT, WarehouseError, 42P01\n"
        "SLA deadline: 2026-11-30 08:30 UTC (BREACHED)\nload: boom"
    )
    assert handoff.document()["sla"] == {
        "hours": 2.5,
        "deadline": "2026-11-30T08:30:00+00:00",
        "status": "BREACHED",
    }
    quiet = Handoff(Environment("DEV", "team-a"), None, None, None, None)
    own = compose(
        {"ALERT_SUBJECT": "$$pipeline_code\n$$status", "ALERT_BODY": "$$trigger"}, values, quiet
    )
    assert (own.subject, own.body) == ("[DEV] SALES FAILED", "FAILURE")
    assert quiet.document()["failure"] is None and quiet.document()["sla"] is None


def test_pipeline_parameters_are_typed():
    assert pipeline_parameter_problems(None) == ([], [])
    assert pipeline_parameter_problems('{"TAGS": ["a"]}') == ([], [])
    assert pipeline_parameter_problems('{"EMAIL_RECIPIENTS": ["a@x.io"]}') == (
        [],
        ["EMAIL_RECIPIENTS"],
    )
    assert pipeline_parameter_problems({"TAGS": "a", "CATCHUP_FLAG": False}) == (
        [
            "TAGS='a'; expected a list of strings; write a JSON list of tags "
            "(1 to 64 lowercase ASCII letters, digits, '-', '_' or ':')"
        ],
        ["CATCHUP_FLAG"],
    )
    assert pipeline_parameter_problems("[1]")[0] == [
        "PIPELINE_PARAMETERS must be a JSON object; it is [1]"
    ]
    assert pipeline_parameter_problems("{")[0][0].startswith(
        "PIPELINE_PARAMETERS is not valid JSON"
    )


def test_each_cycle_is_reported_once_from_its_smallest_code():
    edges = {("B", "C"), ("C", "B"), ("A", "B"), ("X", "Y"), ("Y", "Z"), ("Z", "X")}
    assert cycles(edges) == [["B", "C"], ["X", "Y", "Z"]]
    assert cycles({("A", "B"), ("B", "C")}) == []
