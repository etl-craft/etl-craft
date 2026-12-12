"""A failed parent START exchange still yields an observed process ending."""

import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from etl_craft.agent import loop
from etl_craft.agent.loop import AgentLoop, RunningTask
from etl_craft.core.enums import AttemptStatus, FailureClass, SlotKind
from etl_craft.core.errors import ServerError
from etl_craft.execution.processes import ChildSpec, run_child

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("transport_timeout", [False, True])
def test_failed_start_report_stops_child_and_preserves_ending_evidence(
    tmp_path, monkeypatch, transport_timeout
):
    temporary = tempfile.TemporaryDirectory(dir=tmp_path)
    task = RunningTask(42, SlotKind.PYTHON, tmp_path, temporary, 1000)
    client = Mock()
    failure = ServerError("START response lost; restore the API")
    if transport_timeout:
        failure.__cause__ = TimeoutError()
    client.call.side_effect = failure
    agent = SimpleNamespace(client=client)
    agent._report_started = lambda task, pid, birth: AgentLoop._report_started(
        agent, task, pid, birth
    )
    outcome = run_child(
        ChildSpec(
            (sys.executable, "-c", "import threading; threading.Event().wait()"),
            timeout_seconds=5,
            log_path=tmp_path / "output",
        ),
        cancel=task.cancel,
        on_started=lambda pid: AgentLoop._started(agent, task, pid),
    )
    assert outcome.cancelled
    assert outcome.pid is not None and outcome.process_start is not None
    assert outcome.returncode != 0
    assert task.forced_status == AttemptStatus.FAILED
    assert "42" in task.forced_message
    assert "START" in task.forced_message
    client.call.side_effect = None
    client.token = "test-agent"
    agent.config = Mock()
    monkeypatch.setattr(loop, "process_local_queries", lambda config: False)
    monkeypatch.setattr(loop, "confirm", lambda config, tag: None)
    assert AgentLoop._finish(agent, task, outcome)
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
    temporary.cleanup()


def test_child_exits_without_start_receipt_while_supervisor_lives(tmp_path):
    import json
    import subprocess

    from etl_craft.core.errors import ExitCode

    code = """
from pathlib import Path
from types import SimpleNamespace
import sys
from etl_craft.agent import child
from etl_craft.core.enums import Handler
from etl_craft.core.errors import TransientError

child.START_RECEIPT_SECONDS = 0.2
folder = Path(sys.argv[1])
try:
    child._start_receipt(folder, Handler.PYTHON, SimpleNamespace(attempt_id=42))
except TransientError as error:
    raise SystemExit(error.exit_code) from None
(folder / "task-ran").touch()
"""
    outcome = subprocess.run([sys.executable, "-c", code, str(tmp_path)], timeout=5, check=False)
    assert outcome.returncode == ExitCode.TRANSIENT
    result = json.loads((tmp_path / "result").read_text())
    assert result["status"] == AttemptStatus.FAILED
    assert result["failure"]["kind"] == FailureClass.TRANSIENT
    assert "START was not acknowledged within 0.2s" in result["error_message"]
    assert not (tmp_path / "task-ran").exists()


@pytest.mark.parametrize("in_flight", [False, True])
def test_agent_timeout_names_limit_and_warehouse_cancellation(tmp_path, monkeypatch, in_flight):
    from etl_craft.execution.processes import ChildResult

    temporary = tempfile.TemporaryDirectory(dir=tmp_path)
    source = (
        "task parameter TASK_TIMEOUT_SECONDS"
        if in_flight
        else "default Orchestration.Task_timeout_seconds"
    )
    task = RunningTask(42, SlotKind.PYTHON, tmp_path, temporary, 1000)
    task.timeout_label = f"load.orders: task exceeded its 5s limit ({source})"
    agent = object.__new__(AgentLoop)
    agent.config = Mock()
    agent.client = Mock(token="test-agent")

    def confirm(config, tag, *, observed=None):
        if in_flight and observed is not None:
            observed()
        return None

    monkeypatch.setattr(loop, "process_local_queries", lambda config: False)
    monkeypatch.setattr(loop, "confirm", confirm)
    outcome = ChildResult(ChildSpec(("unused",)), -15, True, 5, "")
    assert agent._finish(task, outcome)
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
    temporary.cleanup()


def test_agent_reports_reaped_trigger_after_child_admission(tmp_path):
    from etl_craft.core.enums import ActionName, AgentReport
    from etl_craft.execution.processes import ChildResult

    (tmp_path / "result").write_text('{"trigger": true}')
    agent = object.__new__(AgentLoop)
    agent.client = Mock()
    temporary = tempfile.TemporaryDirectory(dir=tmp_path)
    task = RunningTask(42, SlotKind.PYTHON, tmp_path, temporary, 1000, trigger=True)
    outcome = ChildResult(
        ChildSpec(("unused",)), 0, False, 0, "", pid=123, process_start="trigger-birth"
    )
    assert agent._finish(task, outcome)
    temporary.cleanup()
    action, ending = agent.client.call.call_args.args
    assert action is ActionName.AGENT_REPORT
    assert ending.operation is AgentReport.END and ending.attempt_id == 42
    assert ending.pid == 123 and ending.process_start == "trigger-birth"
    assert ending.queries_ended
