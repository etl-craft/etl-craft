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


def test_an_escaped_error_keeps_its_class_and_message_as_the_attempt_ending(tmp_path):
    from argparse import Namespace

    from etl_craft.agent.child import escaped_ending
    from etl_craft.core.errors import DrainRefusedError

    work = tmp_path / "work.json"
    error = DrainRefusedError("pipeline_run_id=101, task_id=116: pipeline pause is DRAIN")

    escaped_ending(Namespace(work_file=work, attempt_id=289), error)

    ending = json.loads((tmp_path / "result").read_text(encoding="utf-8"))
    assert ending["attempt_id"] == 289 and ending["status"] == AttemptStatus.FAILED
    assert ending["error_message"] == (
        "DrainRefusedError: pipeline_run_id=101, task_id=116: pipeline pause is DRAIN"
    )
    assert ending["exit_code"] == error.exit_code
    # An ending the process already wrote is kept.
    escaped_ending(Namespace(work_file=work, attempt_id=289), DrainRefusedError("later"))
    assert json.loads((tmp_path / "result").read_text(encoding="utf-8")) == ending
