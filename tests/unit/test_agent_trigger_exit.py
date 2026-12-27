"""However a trigger's process ends, the agent reports it: its run waits for that report."""

import json
from argparse import Namespace
from types import SimpleNamespace

import pytest

from etl_craft.agent.child import escaped_ending
from etl_craft.core.enums import ActionName, AgentReport, AttemptStatus, FailureClass
from etl_craft.core.errors import DrainRefusedError, ServerError
from etl_craft.services.operations.agent_models import AgentReply
from fixtures.agents import agent_loop, exited, running_task

pytestmark = pytest.mark.unit


class Client:
    def __init__(self):
        self.reports = []

    def call(self, action, request):
        assert action == ActionName.AGENT_REPORT  # The log of a handed-off attempt is closed.
        self.reports.append(request)
        return AgentReply()


@pytest.fixture
def trigger(tmp_path):
    """A trigger's process, and an agent that takes its next step; it never asks a warehouse."""
    client = Client()

    def step(outcome, **fields):
        task = running_task(tmp_path, 7, outcome, trigger=True, started_reported=False, **fields)
        loop = agent_loop(client, task)
        loop.options = SimpleNamespace(ceilings=SimpleNamespace(python_slots=None))
        return task, lambda: loop._advance(task) or loop.tasks

    return client, step


@pytest.mark.parametrize("fenced", [False, True])
def test_a_handed_off_trigger_reports_its_reaped_process(trigger, fenced):
    client, step = trigger
    task, advance = step(exited(), fenced=fenced)
    (task.folder / "result").write_text(json.dumps({"trigger": True}), encoding="utf-8")
    assert advance() == {}
    [report] = client.reports
    assert (report.operation, report.status) == (AgentReport.END, AttemptStatus.SUCCESS)
    assert (report.attempt_id, report.pid, report.process_start) == (7, 4242, "boot/17")


@pytest.mark.parametrize(
    ("returncode", "message"),
    [(-9, "killed by SIGKILL (possible container OOM)"), (1, "agent task process exited 1")],
)
def test_a_trigger_that_died_before_it_could_say_so_ends_with_the_reason(
    trigger, returncode, message
):
    client, step = trigger
    _, advance = step(exited(returncode))
    assert advance() == {}
    [report] = client.reports
    assert (report.operation, report.status) == (AgentReport.END, AttemptStatus.FAILED)
    assert (report.pid, report.process_start) == (4242, "boot/17")
    assert message in report.error_message


def test_a_trigger_stopped_while_it_starts_ends_cancelled(trigger):
    client, step = trigger
    _, advance = step(
        exited(-15, cancelled=True),
        forced_status=AttemptStatus.CANCELLED,
        forced_message="cancelled by request",
    )
    assert advance() == {}
    [report] = client.reports
    assert (report.operation, report.status) == (AgentReport.END, AttemptStatus.CANCELLED)


def test_a_fenced_trigger_leaves_it_to_the_api_whether_it_had_started(trigger):
    """Its handoff can commit just before a renewal that no longer names it."""
    client, step = trigger
    _, advance = step(exited(-15, cancelled=True), fenced=True)
    assert advance() == {}
    [report] = client.reports
    assert (report.operation, report.pid) == (AgentReport.EXITED, 4242)


def test_an_escaped_error_keeps_its_class_and_message_as_the_attempt_ending(tmp_path):
    work = tmp_path / "work.json"
    error = DrainRefusedError("pipeline_run_id=101, task_id=116: pipeline pause is DRAIN")

    escaped_ending(Namespace(work_file=work, attempt_id=289), error)

    ending = json.loads((tmp_path / "result").read_text(encoding="utf-8"))
    assert ending["attempt_id"] == 289 and ending["status"] == AttemptStatus.FAILED
    assert ending["error_message"] == (
        "DrainRefusedError: pipeline_run_id=101, task_id=116: pipeline pause is DRAIN"
    )
    assert ending["exit_code"] == error.exit_code
    assert ending["failure"] is None
    # An ending the process already wrote is kept.
    escaped_ending(Namespace(work_file=work, attempt_id=289), DrainRefusedError("later"))
    assert json.loads((tmp_path / "result").read_text(encoding="utf-8")) == ending


def test_a_start_report_that_got_lost_may_be_retried(tmp_path):
    """As the lost start of any other task: the next attempt finds the same child run."""
    escaped_ending(
        Namespace(work_file=tmp_path / "work.json", attempt_id=289), ServerError("no answer")
    )
    ending = json.loads((tmp_path / "result").read_text(encoding="utf-8"))
    assert ending["failure"]["kind"] == FailureClass.TRANSIENT
