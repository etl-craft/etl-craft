"""An agent supervises several tasks: what holds up one of them must not hold up the others."""

import json
import threading
import time
from concurrent.futures import wait
from dataclasses import replace
from types import SimpleNamespace

import pytest

from etl_craft import __version__
from etl_craft.agent import client as transport
from etl_craft.agent import loop as loops
from etl_craft.core.enums import ActionName, AgentReport, AttemptStatus
from etl_craft.core.errors import (
    ConfigurationError,
    LockTimeoutError,
    ServerError,
    StaleTransitionError,
    UsageError,
)
from etl_craft.core.ownership import attempt_holder
from etl_craft.core.text import sha256_hex
from etl_craft.engine.resource_locks import holder_tag
from etl_craft.execution import query_cancellation
from etl_craft.services.operations.agent_models import AgentReply, AgentTask
from etl_craft.services.operations.serialization import encode
from etl_craft.warehouse import questions
from fixtures.agents import agent_loop, exited, resources, running_task, warehouse_config

pytestmark = pytest.mark.unit

TAGS = {
    attempt: holder_tag(attempt_holder(attempt, sha256_hex(b"test-agent"))) for attempt in (7, 8)
}


class Client:
    """Record what the agent reports, and close it once every expected task has ended."""

    token = "test-agent"

    def __init__(self, *expected, unanswered=None):
        self.expected, self.unanswered = set(expected), unanswered
        self.reports, self.tries = [], 0

    def call(self, action, request, **_):
        if request.attempt_id == self.unanswered:
            self.tries += 1
            if self.tries == 3:
                self.loop.closed.set()
            raise ServerError("no answer within 5 s")
        self.reports.append(request)
        self.reported(request)
        if request.operation == AgentReport.END:
            self.expected.discard(request.attempt_id)
            if not self.expected:
                self.loop.closed.set()
        return AgentReply()

    def reported(self, request):
        """Let a test react to a report."""

    def supervise(self, *tasks):
        self.loop = agent_loop(self, *tasks)
        self.loop.stop = self.loop.closed  # An error stops the agent.
        self.loop._monitor()
        assert self.loop.error is None, self.loop.error
        return {(r.attempt_id, r.status) for r in self.reports if r.operation == AgentReport.END}


@pytest.fixture
def warehouse(monkeypatch):
    """Answer at once, for every task, that its statements have ended."""
    monkeypatch.setattr(query_cancellation, "confirm_stopped", lambda *_, **__: None)
    monkeypatch.setattr(questions, "_open", {})
    return monkeypatch


def test_a_report_without_an_answer_holds_up_only_its_own_task(tmp_path, warehouse):
    client = Client(8, unanswered=7)
    ended = client.supervise(
        running_task(tmp_path, 7, exited()), running_task(tmp_path, 8, exited())
    )
    assert ended == {(8, AttemptStatus.FAILED)}


@pytest.mark.parametrize("answers", [True, False])
def test_a_silent_warehouse_holds_up_only_the_task_that_waits_for_it(tmp_path, warehouse, answers):
    """A task that ran out of time asks the warehouse to stop its statements."""
    client = Client(7, 8)
    late = threading.Event()

    def confirm_stopped(config, tag, *, observed=None):
        if tag == TAGS[8]:
            return
        # The warehouse answers for the first task only once the second one has ended.
        assert late.wait(10), "the agent waits for the warehouse"

    def reported(request):
        if request.attempt_id == 8 and answers:
            late.set()

    client.reported = reported
    warehouse.setattr(query_cancellation, "confirm_stopped", confirm_stopped)
    if not answers:
        warehouse.setattr(questions, "ANSWER_SECONDS", 1)
    timed_out = running_task(tmp_path, 7, exited(-15, timed_out=True), timeout_label="P.T: 5s")
    try:
        client.supervise(timed_out, running_task(tmp_path, 8, exited()))
    finally:
        late.set()
    second, first = client.reports
    assert (second.attempt_id, second.status) == (8, AttemptStatus.FAILED)
    assert (first.attempt_id, first.status) == (7, AttemptStatus.TIMED_OUT)
    assert first.queries_ended is answers
    assert ("the warehouse has not answered" in first.error_message) is not answers


def test_a_stop_the_warehouse_cannot_confirm_yet_is_not_repeated_without_a_pause(
    tmp_path, warehouse
):
    failures = [LockTimeoutError("1 statement still runs")]

    def confirm_stopped(config, tag, *, observed=None):
        if failures:
            raise failures.pop()

    warehouse.setattr(query_cancellation, "confirm_stopped", confirm_stopped)
    task = running_task(
        tmp_path,
        7,
        exited(-15, cancelled=True),
        forced_status=AttemptStatus.CANCELLED,
        forced_message="cancelled by request",
    )
    client = Client(7)
    client.loop = loop = agent_loop(client, task)

    def advance():
        """Take one step once the warehouse has answered."""
        loop._asking(task) and wait([task.stopping.answer], timeout=10)
        loop._advance(task)

    advance()
    loop._advance(task)
    [pending] = client.reports
    assert pending.operation == AgentReport.CANCEL
    assert "1 statement still runs" in pending.error_message

    task.exit_retry_at = 0
    advance()
    assert client.reports[1].operation == AgentReport.END
    assert client.reports[1].queries_ended
    assert loop.tasks == {}


STALE = StaleTransitionError("attempt 7: expected a live CLAIMED/RUNNING claim")
WRONG = UsageError("attempt 7: insert_count=-1; expected a count")
FULL = ConfigurationError("log folder: 12 MB free; expected at least 64 MB")


class Refusing:
    """An API that refuses attempt 7's reports, one refusal each, and takes all others."""

    token = "test-agent"

    def __init__(self, *refusals):
        self.refusals, self.reports = list(refusals), {7: [], 8: []}

    def call(self, action, request, **_):
        self.reports[request.attempt_id].append(
            (request.operation, request.status, request.error_message)
            if action == ActionName.AGENT_REPORT
            else action
        )
        if request.attempt_id == 7 and self.refusals:
            raise self.refusals.pop(0)
        return AgentReply({"started_at": "2026-12-27T00:00:00+00:00"})

    def supervise(self, folder, *tasks):
        """Take each task's next step until the agent has forgotten them all, or stops."""
        loop = agent_loop(self, *tasks)
        loop.config = warehouse_config("jdbc:duckdb:none")  # Its statements end with the process.
        steps = iter(range(20))

        def wait(_):
            assert next(steps, None) is not None, "the agent never lets go of the task"
            return loop.stop.is_set() or not loop.tasks

        loop.closed = SimpleNamespace(wait=wait)
        for task in tasks:
            if not task.started_reported:
                loop._started(task, 4242)
        loop._monitor()
        return loop


def succeeded(folder, attempt_id, **fields):
    """A task whose process wrote that it succeeded."""
    task = running_task(folder, attempt_id, exited(), **fields)
    ending = AgentTask(
        version=__version__,
        attempt_id=attempt_id,
        operation=AgentReport.END,
        status=AttemptStatus.SUCCESS,
    )
    (task.folder / "result").write_text(json.dumps(encode(ending)), encoding="utf-8")
    return task


END, EXITED, START = AgentReport.END, AgentReport.EXITED, AgentReport.START
ENDED = (END, AttemptStatus.SUCCESS, None)
FAILED = (END, AttemptStatus.FAILED, str(WRONG))
GONE = (EXITED, None, None)


@pytest.mark.parametrize(
    ("refusals", "reports"),
    [
        pytest.param([WRONG], [ENDED, FAILED], id="the task fails with the reason"),
        pytest.param([WRONG, WRONG], [ENDED, FAILED, GONE], id="and is given up if that fails"),
        pytest.param([WRONG, WRONG, WRONG], [ENDED, FAILED, GONE], id="whatever the API says"),
        pytest.param([STALE], [ENDED, GONE], id="its claim had ended"),
        pytest.param([FULL], None, id="a host that cannot run a process stops its agent"),
    ],
)
def test_a_refused_report_ends_only_its_own_task(tmp_path, refusals, reports):
    client, first = Refusing(*refusals), succeeded(tmp_path, 7)
    if reports is None:
        first = running_task(tmp_path, 7)
        first.future.set_exception(FULL)
    loop = client.supervise(tmp_path, first, succeeded(tmp_path, 8))
    if reports is None:
        assert loop.error is FULL
        return
    assert loop.error is None
    assert client.reports == {7: reports, 8: [ENDED]}


@pytest.mark.parametrize(
    ("refusal", "then"),
    [
        pytest.param(STALE, GONE, id="its claim had ended"),
        pytest.param(WRONG, FAILED, id="its definition cannot be read"),
    ],
)
def test_a_refused_start_report_is_not_repeated(tmp_path, refusal, then):
    client = Refusing(refusal)
    task = running_task(tmp_path, 7, exited(-15, cancelled=True), started_reported=False)
    loop = client.supervise(tmp_path, task)
    assert task.cancel.is_set() and loop.error is None
    assert client.reports[7] == [(START, None, None), then]


def test_an_ending_goes_out_although_the_start_report_gets_no_answer(tmp_path):
    """An API that needs longer for a start than a report may take never answers the repeat."""
    silent = ServerError("no answer within 5 s")
    client = Refusing(silent, silent)
    task = running_task(tmp_path, 7, exited(-15, cancelled=True), started_reported=False)
    client.supervise(tmp_path, task)
    assert [operation for operation, *_ in client.reports[7]] == [START, START, END]


def test_a_refused_part_of_the_log_is_not_sent_again(tmp_path):
    """A second refusal would give the task up, and nobody would learn the reason."""
    client, task = Refusing(WRONG), succeeded(tmp_path, 7)
    (task.folder / "output").write_text("loaded a row\n" * 5000, encoding="utf-8")
    client.supervise(tmp_path, task)
    assert client.reports[7] == [ActionName.AGENT_LOG, FAILED]


def test_a_task_given_up_before_its_process_started_is_reported_too(tmp_path):
    """A stop of its run would wait for ever to hear that nothing of it runs any more."""
    client = Refusing()
    never = exited(-15, cancelled=True)
    never = replace(never, pid=None, process_start=None)
    client.supervise(tmp_path, running_task(tmp_path, 7, never, fenced=True))
    assert client.reports[7] == [GONE]


def test_the_next_renewal_comes_before_a_lease_that_was_renewed_late_runs_out(tmp_path):
    """An answer that took 40 seconds leaves 5 of them, and the usual pause is 10."""
    loop = agent_loop(
        None,
        running_task(tmp_path, 7, deadline=time.monotonic() + 5),
        running_task(tmp_path, 8, deadline=time.monotonic(), fenced=True),
    )
    loop._renew = lambda: None
    pauses = []

    def pause(seconds):
        pauses.append(seconds)
        loop.closed.set()

    loop.wake = SimpleNamespace(wait=pause, clear=lambda: None)
    loop._heartbeats()
    assert pauses == [pytest.approx(2.5, abs=0.5)]


@pytest.fixture
def exchanges(monkeypatch):
    """What an agent sends through the real client, and how long it waits for each answer."""
    sent = []

    def read(self, message, timeout):
        sent.append(
            (
                message.full_url.rsplit("/", 1)[1],
                message.data.decode(),
                pytest.approx(timeout, abs=1),
            )
        )
        if len(sent) <= failing[0]:
            raise TimeoutError("The read operation timed out")
        return AgentReply({"renewed": [], "cancel": [], "lease_seconds": 60, "commands": []})

    failing = [0]
    monkeypatch.setattr(transport.AgentClient, "_read", read)
    return sent, failing


def connected(tmp_path, *tasks):
    """An agent that reports through the real client."""
    loop = agent_loop(None, *tasks)
    loop.client = transport.AgentClient(
        "http://localhost:8000", token="test-agent", deadline=loop._api_deadline
    )
    loop.config = warehouse_config("jdbc:duckdb:none", host_dir=tmp_path)
    loop.options = SimpleNamespace(ceilings=None, declared=None)
    return loop


def test_an_agent_goes_on_after_an_outage_longer_than_its_leases(tmp_path, monkeypatch, exchanges):
    """It stopped the task itself, so it says that the process is gone, and keeps renewing."""
    sent, _ = exchanges
    monkeypatch.setattr(loops, "report", lambda *_: resources())
    lapsed = running_task(
        tmp_path,
        7,
        exited(-9, cancelled=True),
        fenced=True,
        deadline=time.monotonic() - 1,
    )
    loop = connected(tmp_path, lapsed)
    loop._renew()
    loop._advance(lapsed)
    assert [route for route, _, _ in sent] == ["renew", "report"]
    # Renewing its lease again would keep the run waiting for a process that is gone.
    assert '"attempts": []' in sent[0][1]
    assert '"EXITED"' in sent[1][1] and '"boot/17"' in sent[1][1]
    assert loop.tasks == {}


def test_a_repeated_start_report_holds_the_other_tasks_up_only_briefly(tmp_path, exchanges):
    """The first one runs in the task's own thread; the repeat precedes the task's ending."""
    sent, failing = exchanges
    failing[0] = 1
    task = running_task(tmp_path, 7, exited(-15, cancelled=True), started_reported=False)
    loop = connected(tmp_path, task)
    loop._started(task, 4242)
    assert task.forced_status == AttemptStatus.FAILED
    loop._advance(task)
    waits = [(message.split('"operation": "')[1].split('"')[0], wait) for _, message, wait in sent]
    assert waits == [("START", 35), ("START", 5), ("END", 5)]
    assert loop.tasks == {}
