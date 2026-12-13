"""A trigger's process exit is reported even when a renewal fenced it after the handoff."""

import json
import tempfile
import threading
from concurrent.futures import Future
from pathlib import Path

import pytest

from etl_craft.agent.loop import AgentLoop, RunningTask
from etl_craft.core.enums import ActionName, AgentReport, AttemptStatus
from etl_craft.execution.processes import ChildResult, ChildSpec

pytestmark = pytest.mark.unit


class Client:
    def __init__(self):
        self.calls = []

    def call(self, action, request):
        self.calls.append((action, request))


@pytest.mark.parametrize("fenced", [False, True])
def test_a_handed_off_trigger_reports_its_reaped_process(tmp_path, fenced):
    temporary = tempfile.TemporaryDirectory(dir=tmp_path)
    folder = Path(temporary.name)
    (folder / "result").write_text(json.dumps({"trigger": True}), encoding="utf-8")
    done: Future[ChildResult] = Future()
    done.set_result(
        ChildResult(ChildSpec(("python",)), 0, False, 0.1, "", pid=4242, process_start="boot/17")
    )
    task = RunningTask(7, None, folder, temporary, 0.0, future=done, trigger=True, fenced=fenced)
    loop = AgentLoop.__new__(AgentLoop)
    loop.client, loop.lock, loop.tasks = Client(), threading.Lock(), {7: task}

    loop._advance(task)

    [(action, report)] = loop.client.calls
    assert action == ActionName.AGENT_REPORT
    assert (report.operation, report.status) == (AgentReport.END, AttemptStatus.SUCCESS)
    assert (report.attempt_id, report.pid, report.process_start) == (7, 4242, "boot/17")
    assert loop.tasks == {}
