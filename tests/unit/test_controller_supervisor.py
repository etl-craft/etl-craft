"""The controller drops a run it cannot go on with, and serves only as a service account."""

import contextvars
import logging
import threading
import time
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import OperationalError

from etl_craft.controller.supervisor import _Supervisor, serve
from etl_craft.core.actor import Actor, ActorKind
from etl_craft.core.enums import DeploymentTopology
from etl_craft.core.errors import (
    ConfigurationError,
    ConnectionTestError,
    EngineDbError,
    RunStateError,
)
from etl_craft.services.operations import OperationContext
from fixtures.races import paused_after

pytestmark = pytest.mark.unit


def test_a_controller_signed_in_as_a_person_is_refused_before_it_starts():
    ctx = OperationContext(None, None, Actor("pat", ActorKind.USER))
    with pytest.raises(
        ConfigurationError, match="kind=USER; expected SERVICE; set ETL_CRAFT_TOKEN"
    ):
        serve(ctx, threading.Event())


def steps(closed, error=None):
    try:
        if error is not None:
            raise error
        yield 1.0
    finally:
        closed.append(True)


def test_a_run_that_fails_to_advance_is_dropped_closed_and_logged(caplog):
    supervisor = _Supervisor(None, threading.Event(), None)
    closed = []
    supervisor.jobs[7] = (steps(closed, RunStateError("lease lost")), contextvars.copy_context())
    with caplog.at_level(logging.ERROR, "etl_craft.controller.supervisor"):
        supervisor.advance(7)
    assert supervisor.jobs == {}
    assert closed == [True]
    assert "pipeline_run_id=7: controller could not finish run" in caplog.text


def test_shutdown_stops_every_run_at_once_even_when_one_cannot_be_closed(monkeypatch):
    """Each run waits for its own tasks to stop; one after another they would outlast the grace."""
    limits = SimpleNamespace(shutdown_grace_seconds=0)
    config = SimpleNamespace(limits=limits, deployment=DeploymentTopology.CONTROLLER)
    supervisor = _Supervisor(SimpleNamespace(config=config), threading.Event(), SimpleNamespace())
    monkeypatch.setattr(supervisor, "_unowned", lambda _: False)
    both, closed = threading.Barrier(2, timeout=10), []

    def stopping(run_id):
        try:
            yield 1.0
        finally:
            both.wait()
            closed.append(run_id)
            if run_id == 7:
                raise RunStateError("run 7: could not release its lease")

    for run_id in (7, 8):
        steps = stopping(run_id)
        next(steps)
        supervisor.jobs[run_id] = (steps, contextvars.copy_context())
    with pytest.raises(RunStateError, match="run 7"):
        supervisor.drain(1)
    assert sorted(closed) == [7, 8]


def test_a_run_that_takes_a_step_stays_in_the_working_set():
    supervisor = _Supervisor(None, threading.Event(), None)
    closed = []
    supervisor.jobs[7] = (steps(closed), contextvars.copy_context())
    supervisor.advance(7)
    assert list(supervisor.jobs) == [7]
    assert closed == []


@pytest.mark.parametrize(
    "error",
    [
        OperationalError(None, None, OSError("offline")),
        ConnectionError(),
        ConnectionTestError("SALES: a connection test failed"),
    ],
)
def test_transient_advance_retries_the_run_on_the_next_pass(error, monkeypatch):
    supervisor = _Supervisor(None, threading.Event(), None)
    closed = []
    supervisor.jobs[7] = (steps(closed, error), contextvars.copy_context())
    run = SimpleNamespace(pipeline_run_id=7)
    adopted = []
    monkeypatch.setattr(type(supervisor.working), "refresh", lambda *_: [run])
    monkeypatch.setattr(supervisor, "_unowned", lambda _: True)
    monkeypatch.setattr(supervisor, "_adopt", adopted.append)

    with paused_after(
        supervisor._advance_runs,
        owner=type(supervisor.working),
        name="refresh",
        when=lambda *_: True,
    ):
        assert closed == [True]
        assert 7 in supervisor.jobs

    assert adopted == []
    supervisor._advance_runs()
    assert adopted == []
    due, _ = supervisor.retry_after[7]
    monkeypatch.setattr(time, "monotonic", lambda: due)
    supervisor._advance_runs()
    assert adopted == [run]


def test_a_failed_terminal_write_logs_once_with_exponential_backoff(monkeypatch, caplog):
    supervisor = _Supervisor(None, threading.Event(), None)
    now = 10.0
    monkeypatch.setattr(time, "monotonic", lambda: now)
    error = EngineDbError("could not record FAILED")
    for delay in (2, 4, 8, 16, 32, 60, 60):
        supervisor.jobs[7] = (steps([], error), contextvars.copy_context())
        supervisor.advance(7)
        due, actual = supervisor.retry_after[7]
        assert actual == delay and due == now + delay
        assert supervisor.jobs[7] is None
        now = due
    assert caplog.text.count("could not record FAILED") == 1
