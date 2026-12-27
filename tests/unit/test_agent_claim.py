"""Which slots an agent offers when it asks for work, and when a claimed task starts."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from etl_craft.agent import loop as loops
from etl_craft.core.enums import ActionName, SecretsSource, SlotKind
from etl_craft.core.errors import PermissionDeniedError
from etl_craft.services.operations.agent_models import AgentReply
from fixtures.agents import agent_loop, exited, running_task

pytestmark = pytest.mark.unit


class Client:
    """Answer each claim with the next reply, and refuse reports if told to."""

    token = "test-agent"

    def __init__(self, *replies, refusal=None):
        self.replies, self.refusal, self.reported = list(replies), refusal, []

    def call(self, action, request, *, timeout=None):
        if action == ActionName.AGENT_CLAIM:
            self.offered = request.free_kinds
            return AgentReply(self.replies.pop(0) if self.replies else None)
        self.reported.append(request.attempt_id)
        if self.refusal is not None:
            raise self.refusal
        return AgentReply()


@pytest.mark.parametrize(
    ("fenced", "outcome", "offered"),
    [
        pytest.param(False, None, True, id="the API counts it and frees its slot when it ends"),
        pytest.param(True, None, False, id="the API gave up on it but its process is alive"),
        pytest.param(True, exited(), True, id="its process has exited"),
    ],
)
def test_a_full_agent_offers_a_slot_unless_an_abandoned_process_holds_it(
    tmp_path, fenced, outcome, offered
):
    client = Client()
    agent_loop(client, running_task(tmp_path, 7, outcome, fenced=fenced))._claim()
    assert (SlotKind.PYTHON in client.offered) is offered


def test_an_abandoned_process_counts_beside_the_tasks_the_api_knows(tmp_path):
    """The API would hand out the second slot, which the abandoned process still uses."""
    client = Client()
    tasks = running_task(tmp_path, 7, fenced=True), running_task(tmp_path, 8)
    agent_loop(client, *tasks, slots=(4, 2, 2))._claim()
    assert client.offered == (SlotKind.WAREHOUSE,)


def test_two_claimed_tasks_never_wait_for_each_other(tmp_path):
    """Their slots can go while they wait, when the container's limits are lowered."""
    first, second = running_task(tmp_path, 7), running_task(tmp_path, 8)
    loop = agent_loop(Client(), first, second)
    assert loop._room(SlotKind.PYTHON, first)
    assert not loop._room(SlotKind.PYTHON, second)


@pytest.fixture
def claimed(tmp_path, monkeypatch):
    """Attempt 8, claimed while an old process still has its slot, and how to go on from there."""
    old = running_task(tmp_path, 7)
    task = {
        "attempt_id": 8,
        "attempt": 1,
        "handler": "PYTHON",
        "task_params": {},
        "pipeline_code": "P",
        "task_code": "T",
    }
    work = {"task": task, "lease_seconds": 60, "timeout_seconds": 5}
    loop = agent_loop(Client(work | {"credential": "c", "holder_id": "attempt:8:a"}), old)
    loop.config = SimpleNamespace(
        config_path=Path("craft-connector.yml"),
        project_dir=tmp_path,
        logs=SimpleNamespace(tail_bytes=100),
        source=SimpleNamespace(type=SecretsSource.ENVIRONMENT),
        settings=(),
    )
    loop.options = SimpleNamespace(pool="default", api="http://localhost:8000")
    loop.owner, loop.birth = "1", "boot/1"
    loop.executor = loops.ThreadPoolExecutor(3)
    started_after_exit = []
    monkeypatch.setattr(
        loops, "run_child", lambda spec, **_: started_after_exit.append(old.exited) or exited()
    )
    old.exited = False

    def after_a_while(happens):
        """Let something happen once the task has looked for its slot three times."""
        looks = []

        def wait(seconds):
            looks.append(seconds)
            if len(looks) == 3:
                happens(old, loop.tasks[8])

        loop.closed = SimpleNamespace(wait=wait)
        loop._claim()
        loop.executor.shutdown(wait=True)
        outcome = loop.tasks[8].future.result()
        loop._forget(loop.tasks[8])
        return outcome, started_after_exit

    return after_a_while


def test_a_claimed_task_starts_only_once_the_process_in_its_slot_has_exited(claimed):
    """The API can free a slot during an open poll, before the agent knows and stops the process."""

    def exit_first(old, _):
        old.exited = True
        old.future.set_result(exited(-9))

    outcome, started_after_exit = claimed(exit_first)
    assert started_after_exit == [True] and outcome.pid is not None


def test_a_task_stopped_while_it_waits_for_its_slot_starts_no_process(claimed):
    """The API may have given up on it: it would refuse the start report."""
    outcome, started = claimed(lambda old, waiting: waiting.cancel.set())
    assert started == []
    assert outcome.cancelled and outcome.pid is None


STOPS_PENDING = {"controls_pending": True, "cleanup": []}


@pytest.mark.parametrize("refusal", [None, PermissionDeniedError("no pending control")])
def test_an_agent_confirms_only_the_stops_it_does_not_supervise(tmp_path, monkeypatch, refusal):
    """A process that still ends can send one more statement; and a stop may complete meanwhile."""
    asked = []
    monkeypatch.setattr(loops, "confirm_promptly", lambda config, tag: asked.append(tag))
    client = Client(STOPS_PENDING | {"cleanup": [7, 9]}, refusal=refusal)
    loop = agent_loop(client, running_task(tmp_path, 7, fenced=True))
    loop._claim()
    assert asked == [loop._tag(9)]
    assert client.reported == [9]


def test_an_agent_asks_ever_less_often_while_a_stop_is_pending():
    """The API answers at once then, and a warehouse can take minutes to confirm a stop."""
    pending = [STOPS_PENDING] * 9
    loop = agent_loop(Client(*pending, None, STOPS_PENDING))
    pauses = []
    loop.stop = SimpleNamespace(wait=pauses.append)
    for _ in range(11):
        loop._claim()
    assert pauses == pytest.approx([0.1, 0.2, 0.4, 0.8, 1.6, 3.2, 6.4, 12.8, 15, 0.1])
