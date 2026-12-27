"""A failed parent START exchange still yields an observed process ending."""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from etl_craft.core.enums import AttemptStatus, FailureClass
from etl_craft.core.errors import ServerError
from etl_craft.execution import query_cancellation
from etl_craft.execution.processes import ChildSpec, run_child
from fixtures.agents import agent_loop, exited, running_task

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("transport_timeout", [False, True])
def test_failed_start_report_stops_child_and_preserves_ending_evidence(
    tmp_path, monkeypatch, transport_timeout
):
    task = running_task(tmp_path, 42, started_reported=False)
    client = Mock(token="test-agent")
    failure = ServerError("START response lost; restore the API")
    if transport_timeout:
        failure.__cause__ = TimeoutError()
    client.call.side_effect = failure
    agent = agent_loop(client, task)
    outcome = run_child(
        ChildSpec(
            (sys.executable, "-c", "import threading; threading.Event().wait()"),
            timeout_seconds=5,
            log_path=tmp_path / "output",
        ),
        cancel=task.cancel,
        on_started=lambda pid: agent._started(task, pid),
    )
    assert outcome.cancelled
    assert outcome.pid is not None and outcome.process_start is not None
    assert outcome.returncode != 0
    assert task.forced_status == AttemptStatus.FAILED
    assert "42" in task.forced_message
    assert "START" in task.forced_message
    client.call.side_effect = None
    monkeypatch.setattr(query_cancellation, "confirm_stopped", lambda *_, **__: None)
    assert agent._finish(task, outcome)
    ending = client.call.call_args.args[1]
    start = client.call.call_args_list[-2].args[1]
    assert start.pid == outcome.pid and start.process_start == outcome.process_start
    assert task.started_reported
    assert ending.status == AttemptStatus.FAILED
    assert ending.pid == outcome.pid
    assert ending.process_start == outcome.process_start
    assert ending.failure is not None and ending.failure.kind == FailureClass.TRANSIENT
    assert ending.failure.source == ("TimeoutError" if transport_timeout else "ServerError")
    assert ending.queries_ended
    assert "START" in ending.error_message


def test_a_child_waits_until_its_supervisor_confirms_the_start(tmp_path, monkeypatch):
    """However slow the API is, only the supervisor or the lease ends the wait."""
    from etl_craft.agent import child
    from etl_craft.core.enums import Handler

    hours = iter(range(0, 36000, 3600))

    def wait(_seconds):
        if next(hours) == 3 * 3600:
            (tmp_path / "started").write_text('{"trigger": false}')

    monkeypatch.setattr(child, "time", SimpleNamespace(monotonic=lambda: next(hours), sleep=wait))
    receipt = child._start_receipt(tmp_path, Handler.PYTHON, SimpleNamespace(attempt_id=42))
    assert receipt == {"trigger": False}


@pytest.mark.parametrize("in_flight", [False, True])
def test_agent_timeout_names_limit_and_warehouse_cancellation(tmp_path, monkeypatch, in_flight):
    source = (
        "task parameter TASK_TIMEOUT_SECONDS"
        if in_flight
        else "default Orchestration.Task_timeout_seconds"
    )
    label = f"load.orders: task exceeded its 5s limit ({source})"
    task = running_task(tmp_path, 42, exited(-15, timed_out=True), timeout_label=label)
    agent = agent_loop(Mock(token="test-agent"), task)

    def confirm_stopped(config, tag, *, observed=None):
        if in_flight:
            observed()

    monkeypatch.setattr(query_cancellation, "confirm_stopped", confirm_stopped)
    assert agent._finish(task, task.future.result())
    ending = agent.client.call.call_args.args[1]
    assert ending.status == AttemptStatus.TIMED_OUT
    assert ending.error_message in ending.task_log
    for part in (
        "load.orders",
        "5s limit",
        source,
        "session",
        "check the warehouse",
        "raise the limit",
        "in-flight warehouse queries cancelled"
        if in_flight
        else "no in-flight warehouse queries found",
    ):
        assert part in ending.error_message
