"""Automatic retries retain attempt history and release agent slots while delayed."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from etl_craft.core.actor import current_actor
from etl_craft.core.enums import DeploymentTopology
from etl_craft.core.errors import StaleTransitionError
from etl_craft.core.graph import build_graph
from etl_craft.engine import transitions
from etl_craft.engine.repository.dependencies import fetch_pipeline_graph
from etl_craft.execution import scheduler as scheduling
from etl_craft.execution.attempt_admission import admit_attempt
from etl_craft.execution.attempt_types import TaskRun
from etl_craft.execution.gates import Clock
from etl_craft.execution.pipeline import run_pipeline
from etl_craft.execution.pools import Capacity, ExecutionHandle, HandleState, HandleStatus
from etl_craft.execution.retries import refresh_retries
from etl_craft.execution.runner import run_task
from etl_craft.execution.scheduler import Scheduler
from fixtures.metadata import add_dependency, add_pipeline, add_task, start_run
from integration.execution.test_pipeline import CHILD, statuses
from integration.execution.test_pipeline import (
    child_can_import_fixtures as child_can_import_fixtures,
)
from integration.execution.test_pipeline import config as config

pytestmark = pytest.mark.usefixtures("selected_default_project")


def attempts(engine, run):
    with engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT a.ATTEMPT_ID AS attempt_id, a.TASK_RUN_ID AS task_run_id, "
                "a.ATTEMPT_NUMBER AS attempt_number, a.STATUS AS status, (a.RETRYABLE_FLAG='Y') AS "
                "retryable, "
                "a.LEASE_OWNER_ID AS owner_id, a.RETRY_NOT_BEFORE AS not_before FROM "
                "AUD_TASK_ATTEMPTS a "
                "JOIN AUD_TASK_RUNS r ON r.TASK_RUN_ID=a.TASK_RUN_ID "
                "WHERE r.PIPELINE_RUN_ID=:run ORDER BY a.ATTEMPT_ID"
            ),
            {"run": run},
        ).all()


@pytest.mark.parametrize(("single", "force"), [(False, False), (True, False), (False, True)])
def test_two_failures_then_success_and_no_early_failure_alert(engine_db, config, single, force):
    engine = engine_db.engine
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        task = add_task(
            conn,
            pipeline,
            "load",
            BEHAVIOUR="retry",
            RETRIES="2",
            RETRY_DELAY_SECONDS="1" if force else "0",
            RETRY_BACKOFF="1",
        )
        if single:
            run = start_run(conn, pipeline)
        else:
            after = add_task(conn, pipeline, "after", BEHAVIOUR="succeed")
            alert = add_task(conn, pipeline, "alert", BEHAVIOUR="succeed")
            add_dependency(conn, pipeline, after, task)
            add_dependency(conn, pipeline, alert, task, "FAILURE")
    outcome = (
        run_task(engine, config, "P", "load", child=CHILD)
        if single
        else run_pipeline(engine, config, "P", child=CHILD, force=force, clock=Clock())
    )
    assert outcome.status == "SUCCESS"
    if not single:
        run = outcome.pipeline_run_id
        assert statuses(engine, run)["after"][0] == "SUCCESS"
        assert statuses(engine, run)["alert"][0] == ("SUCCESS" if force else "SKIPPED")
    rows = [r for r in attempts(engine, run) if r.attempt_number <= 3]
    load = [r for r in rows if r.task_run_id == rows[0].task_run_id]
    assert [r.status for r in load] == ["FAILED", "FAILED", "SUCCESS"]
    assert len({r.owner_id for r in load}) == 3
    assert len({r.task_run_id for r in load}) == 1


def test_a_local_retry_keeps_the_options_its_task_was_admitted_with(engine_db, config):
    """Without them a business-rule rerun would skip the rules that had already succeeded."""
    engine = engine_db.engine
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        task = add_task(conn, pipeline, "load", RETRIES="2", RETRY_DELAY_SECONDS="0")
        run = start_run(conn, pipeline)
    first = admit_attempt(engine, config, TaskRun("P", "load", task, run, True), rerun=True)
    with engine.begin() as conn:
        transitions.claim_attempt(
            conn,
            first.attempt_id,
            current_actor(),
            owner="first",
            lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
        )
        transient_failure(conn, first.attempt_id)
        transitions.finish_attempt(conn, first.attempt_id, "FAILED", current_actor(), owner="first")
    assert task in refresh_retries(engine, config, run, {task})[0]
    retry = admit_attempt(engine, config, TaskRun("P", "load", task, run, False))
    assert retry.attempt_number == 2
    assert (retry.force, retry.rerun) == (True, True)


def test_sql_guard_never_retries(engine_db, config):
    engine = engine_db.engine
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        add_task(conn, pipeline, "load", BEHAVIOUR="guard", RETRIES="2", RETRY_DELAY_SECONDS="0")
    outcome = run_pipeline(engine, config, "P", child=CHILD)
    rows = attempts(engine, outcome.pipeline_run_id)
    assert outcome.status == "FAILED"
    assert len(rows) == 1 and rows[0].status == "FAILED" and not rows[0].retryable


def test_delayed_retry_is_persisted_and_cannot_be_claimed_early(engine_db, config):
    engine = engine_db.engine
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        task = add_task(conn, pipeline, "load", RETRIES="2", RETRY_DELAY_SECONDS="60")
        run = start_run(conn, pipeline)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        first = transitions.queue_attempt(conn, summary, current_actor())
        transitions.claim_attempt(
            conn,
            first,
            current_actor(),
            owner="first",
            lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
        )
        transient_failure(conn, first)
        transitions.finish_attempt(conn, first, "FAILED", current_actor(), owner="first")
    waiting, exhausted = refresh_retries(engine, config, run, {task})
    assert task in waiting and not exhausted and waiting[task] > datetime.now(UTC)
    assert refresh_retries(engine, config, run, {task}) == (waiting, exhausted)
    rows = attempts(engine, run)
    assert [r.status for r in rows] == ["FAILED", "QUEUED"]
    with engine.begin() as conn:
        with pytest.raises(StaleTransitionError):
            transitions.claim_attempt(
                conn,
                rows[-1].attempt_id,
                current_actor(),
                owner="early",
                lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
            )
        with pytest.raises(StaleTransitionError):
            transitions.queue_attempt(conn, summary, current_actor(), previous_attempt_id=first)


def test_lost_attempt_retries_with_a_new_owner(engine_db, config):
    engine = engine_db.engine
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        task = add_task(
            conn, pipeline, "load", RETRIES="1", RETRY_DELAY_SECONDS="0", BEHAVIOUR="succeed"
        )
        run = start_run(conn, pipeline)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        first = transitions.queue_attempt(conn, summary, current_actor())
        transitions.claim_attempt(
            conn,
            first,
            current_actor(),
            owner="lost-agent",
            lease_expires_at=datetime.now(UTC) - timedelta(seconds=1),
        )
        transitions.lose_attempt(conn, first, current_actor(), owner="lost-agent")
    outcome = run_task(engine, config, "P", "load", child=CHILD)
    rows = attempts(engine, run)
    assert outcome.status == "SUCCESS"
    assert [r.status for r in rows] == ["LOST", "SUCCESS"]
    assert rows[1].owner_id != rows[0].owner_id
    assert rows[1].task_run_id == rows[0].task_run_id


def test_delayed_retry_does_not_take_the_only_worker_slot(engine_db, config):
    import time
    from dataclasses import replace

    from etl_craft.execution.pipeline import pipeline_steps

    engine = engine_db.engine
    config = replace(config, limits=replace(config.limits, max_parallel_tasks=1))
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        task = add_task(conn, pipeline, "delayed", RETRIES="1", RETRY_DELAY_SECONDS="3600")
        add_task(conn, pipeline, "independent", BEHAVIOUR="succeed")
        run = start_run(conn, pipeline)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        first = transitions.queue_attempt(conn, summary, current_actor())
        transitions.claim_attempt(
            conn,
            first,
            current_actor(),
            owner="failed-agent",
            lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
        )
        transient_failure(conn, first)
        transitions.finish_attempt(conn, first, "FAILED", current_actor(), owner="failed-agent")
    steps = pipeline_steps(engine, config, "P", child=CHILD)
    deadline = time.monotonic() + 10
    try:
        while statuses(engine, run).get("independent", (None,))[0] != "SUCCESS":
            assert time.monotonic() < deadline
            next(steps)
            time.sleep(0.01)
    finally:
        steps.close()
    rows = attempts(engine, run)
    assert len([r for r in rows if r.status == "QUEUED"]) == 1
    waiting, _ = refresh_retries(engine, config, run, {task})
    assert waiting[task] > datetime.now(UTC)
    assert len(attempts(engine, run)) == 3
    resumed = pipeline_steps(engine, config, "P", child=CHILD)
    try:
        assert next(resumed) > 3500
        assert refresh_retries(engine, config, run, {task})[0] == waiting
        assert len(attempts(engine, run)) == 3
    finally:
        resumed.close()


@pytest.mark.parametrize(
    "behaviour,timeout,expected", [("fail", "0", "FAILED"), ("sleep", "1", "TIMED_OUT")]
)
def test_retry_budget_is_exhausted_for_failure_and_timeout(
    engine_db, config, behaviour, timeout, expected
):
    engine = engine_db.engine
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        add_task(
            conn,
            pipeline,
            "load",
            BEHAVIOUR=behaviour,
            RETRIES="1",
            RETRY_DELAY_SECONDS="0",
            TASK_TIMEOUT_SECONDS=timeout,
        )
    outcome = run_pipeline(engine, config, "P", child=CHILD)
    assert outcome.status == "FAILED"
    assert [r.status for r in attempts(engine, outcome.pipeline_run_id)] == [expected, expected]


def test_cancelled_attempt_never_retries(engine_db, config):
    engine = engine_db.engine
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        task = add_task(conn, pipeline, "load", RETRIES="3", RETRY_DELAY_SECONDS="0")
        run = start_run(conn, pipeline)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, current_actor())
        transitions.cancel_attempt(
            conn, attempt, current_actor(), error_message="operator cancelled"
        )
    assert refresh_retries(engine, config, run, {task}) == ({}, set())
    assert len(attempts(engine, run)) == 1


def transient_failure(conn, attempt_id):
    from etl_craft.core.enums import FailureClass
    from etl_craft.core.failures import Failure

    transitions.record_attempt_failure(
        conn, attempt_id, Failure(FailureClass.TRANSIENT, "TransientError")
    )


def test_unclassified_error_does_not_retry_by_default(engine_db, config):
    engine = engine_db.engine
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        add_task(conn, pipeline, "load", BEHAVIOUR="raise", RETRIES="3", RETRY_DELAY_SECONDS="0")
    outcome = run_pipeline(engine, config, "P", child=CHILD)
    assert outcome.status == "FAILED"
    assert len(attempts(engine, outcome.pipeline_run_id)) == 1


class OneSlotPool:
    """Keep what is submitted, and report every attempt as running until ``ended`` is set."""

    name = "local"
    status_reads_engine = False

    def __init__(self):
        self.ended = False
        self.submitted = []

    def capacity(self):
        return Capacity({"PYTHON": 1, "WAREHOUSE": 1}, {"PYTHON": 1, "WAREHOUSE": 1})

    def submit(self, spec):
        self.submitted.append(spec.attempt_id)
        return ExecutionHandle(self.name, spec.attempt_id)

    def status(self, handle):
        return HandleStatus(handle, HandleState.ENDED if self.ended else HandleState.RUNNING)


def one_task(engine, config, attempts=(), *, agents=False, **parameters):
    """Return a run's scheduler, its pool and its task, after ``attempts`` ended as named."""
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        task = add_task(conn, pipeline, "load", RETRY_DELAY_SECONDS="0", **parameters)
        run = start_run(conn, pipeline)
        for status in attempts:
            summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
            attempt = transitions.queue_attempt(conn, summary, current_actor())
            if status != "QUEUED":
                transitions.claim_attempt(
                    conn,
                    attempt,
                    current_actor(),
                    owner="agent",
                    lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
                )
            if status == "FAILED":
                transient_failure(conn, attempt)
                transitions.finish_attempt(conn, attempt, "FAILED", current_actor(), owner="agent")
        data = fetch_pipeline_graph(conn, pipeline)
    if agents:
        config = replace(config, deployment=DeploymentTopology.CONTROLLER_AGENTS)
    pool = OneSlotPool()
    scheduler = Scheduler(
        engine,
        config,
        "P",
        pipeline,
        run,
        {task: "load"},
        build_graph(data.tasks, data.same_pipeline_edges),
        force=False,
        clock=Clock(),
        child=CHILD,
        pool=pool,
        paused=lambda: False,
        settle=lambda *_: [],
    )
    return scheduler, pool, task


def test_scheduler_observes_a_retry_agents_can_claim_before_dispatch(engine_db, config):
    engine = engine_db.engine
    scheduler, pool, task = one_task(engine, config, ["FAILED"], agents=True, RETRIES="1")
    pool.capacity = lambda: Capacity({"PYTHON": 1}, {"PYTHON": 0})
    try:
        assert not scheduler.step()
        _, retry = attempts(engine, scheduler.pipeline_run_id)
        assert retry.status == "QUEUED"
        assert scheduler.jobs[task] == ExecutionHandle("queue", retry.attempt_id)
        assert task in scheduler.attempted
    finally:
        pool.ended = True
        scheduler.close()


def test_a_failure_the_next_controller_observes_gets_no_extra_try(engine_db, config):
    """An agent's task that a new controller found running is subject to its own retries only."""
    engine = engine_db.engine
    scheduler, pool, _ = one_task(engine, config, ["CLAIMED"], agents=True, RETRIES="0")
    assert not scheduler.step()
    (running,) = attempts(engine, scheduler.pipeline_run_id)
    with engine.begin() as conn:
        transitions.finish_attempt(
            conn, running.attempt_id, "FAILED", current_actor(), owner="agent"
        )
    pool.ended = True
    scheduler.engine_due = None
    assert any(scheduler.step() for _ in range(4)), "the run never settles"
    assert pool.submitted == []
    assert [a.status for a in attempts(engine, scheduler.pipeline_run_id)] == ["FAILED"]


@pytest.mark.parametrize("lost", ["the admission's answer", "the submission"])
def test_an_attempt_claimed_while_the_engine_db_was_away_is_observed(
    engine_db, config, monkeypatch, lost
):
    """Its admission had committed, so an agent can claim it before the step is repeated."""
    engine = engine_db.engine
    scheduler, pool, task = one_task(engine, config, agents=True)

    def dropped(work):
        def once(*args, **kwargs):
            monkeypatch.undo()
            work(*args, **kwargs)
            raise OperationalError("SELECT 1", {}, Exception("server closed the connection"))

        return once

    if lost == "the submission":
        monkeypatch.setattr(pool, "submit", dropped(pool.submit))
    else:
        admit = scheduling.admit_attempt
        monkeypatch.setattr(scheduling, "admit_attempt", dropped(admit))
    try:
        with pytest.raises(OperationalError):
            scheduler.step()
        (admitted,) = attempts(engine, scheduler.pipeline_run_id)
        with engine.begin() as conn:
            transitions.claim_attempt(
                conn,
                admitted.attempt_id,
                current_actor(),
                owner="agent",
                lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
            )
        scheduler.engine_due = None
        assert not any(scheduler.step() for _ in range(4)), "the run settles under its task"
        assert scheduler.jobs[task].attempt_id == admitted.attempt_id
        with engine.begin() as conn:
            transitions.finish_attempt(
                conn, admitted.attempt_id, "SUCCESS", current_actor(), owner="agent"
            )
        pool.ended = True
        scheduler.engine_due = None
        assert any(scheduler.step() for _ in range(4)), "the run never settles"
    finally:
        scheduler.jobs.clear()
        scheduler.close()


@pytest.mark.parametrize("earlier", [[], ["FAILED"]])
def test_a_queued_attempt_that_may_no_longer_start_ends_with_the_reason(
    engine_db, config, caplog, earlier
):
    """Left queued, it was offered and refused again on every step, and the run never ended."""
    engine = engine_db.engine
    scheduler, pool, _ = one_task(
        engine, config, earlier or ["QUEUED"], RETRIES="1", RETRY_ON="ANY"
    )
    with engine.begin() as conn:
        conn.execute(text("UPDATE CFG_POOLS SET ACTIVE_FLAG='N'"))
    assert any(scheduler.step() for _ in range(4)), "the run never settles"
    assert pool.submitted == []
    ended = attempts(engine, scheduler.pipeline_run_id)[-1]
    assert ended.status == "CANCELLED"
    with engine.connect() as conn:
        message = conn.execute(
            text("SELECT ERROR_MESSAGE FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
            {"id": ended.attempt_id},
        ).scalar_one()
    assert message.startswith("could not run: ") and "pool" in message
    assert caplog.text.count("load: could not run") == 1
