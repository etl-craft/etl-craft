"""Two processes may start one queued run: one admits it, and nobody reports a false state."""

import logging
import threading
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from etl_craft.controller.supervisor import _Supervisor
from etl_craft.core.actor import SYSTEM_ACTOR, current_actor
from etl_craft.core.enums import ApiRole, RunStatus
from etl_craft.core.errors import RunStateError, StaleTransitionError
from etl_craft.engine import runlog, transitions
from etl_craft.execution import run_start
from etl_craft.execution.pipeline import run_pipeline
from etl_craft.execution.run_start import init_pipeline_run
from etl_craft.services.operations import OperationContext
from fixtures.metadata import add_pipeline, add_pipeline_dependency, start_run, upstream_run
from fixtures.races import two_at_once


@pytest.mark.chaos
def test_simultaneous_initializers_leave_one_active_run(engine_db):
    db = engine_db
    with db.engine.begin() as conn:
        add_pipeline(conn, "P")

    def initialize(key):
        try:
            return init_pipeline_run(
                db.engine, db.config, "P", selector=runlog.RunSelector(run_key=key)
            )
        except RunStateError as error:
            return error

    results = two_at_once(
        lambda: initialize("first"),
        lambda: initialize("second"),
        at="etl_craft.execution.run_start.check_gate_now",
    )
    winners = [result for result in results if not isinstance(result, RunStateError)]
    refused = [result for result in results if isinstance(result, RunStateError)]
    assert len(winners) == len(refused) == 1
    assert "another process started" in str(refused[0])
    with db.engine.connect() as conn:
        statuses = conn.execute(text("SELECT STATUS FROM AUD_PIPELINES_RUN_LOG")).scalars().all()
        assert statuses.count("IN-PROGRESS") == 1
        assert all(status in {"IN-PROGRESS", "QUEUED"} for status in statuses)


def test_a_fault_between_run_creation_and_skipping_rolls_back(cli_project):
    project = cli_project
    with project.engine.begin() as conn:
        upstream = add_pipeline(conn, "UP")
        add_pipeline_dependency(conn, project.pipeline_id, upstream)
        failed, _ = upstream_run(conn, upstream, {}, status="FAILED")
        assert failed is not None
    code, output = project.run("deploy")
    assert code == 0, output
    code, output = project.run(
        "run",
        "--reason",
        "test requested run",
        "--pipeline-code",
        "P",
        fault="pipeline.after_insert",
    )
    assert code != 0, output
    downstream_status = (
        "SELECT r.STATUS FROM AUD_PIPELINES_RUN_LOG r JOIN CFG_PIPELINES p "
        "ON p.PIPELINE_ID=r.PIPELINE_ID WHERE p.PIPELINE_CODE='P'"
    )
    with project.engine.connect() as conn:
        assert conn.execute(text(downstream_status)).scalar_one() == "QUEUED"
    code, output = project.run("run", "--reason", "test requested run", "--pipeline-code", "P")
    assert code == 0, output
    project.wait_for(downstream_status, expected="SKIPPED")


def test_initializer_accepts_its_exact_run_admitted_by_the_server(engine_db, monkeypatch):
    db = engine_db
    with db.engine.begin() as conn:
        add_pipeline(conn, "P")
    check = run_start.check_gate_now

    def server_admits(engine, run_id, pipeline_id, **kwargs):
        result = check(engine, run_id, pipeline_id, **kwargs)
        with engine.begin() as conn:
            transitions.admit_run(conn, run_id, current_actor())
        return result

    monkeypatch.setattr(run_start, "check_gate_now", server_admits)
    outcome = init_pipeline_run(db.engine, db.config, "P")
    assert outcome.status == "IN-PROGRESS"
    with db.engine.connect() as conn:
        assert conn.execute(
            text("SELECT PIPELINE_RUN_ID, STATUS FROM AUD_PIPELINES_RUN_LOG")
        ).one() == (outcome.pipeline_run_id, "IN-PROGRESS")
        assert conn.execute(text("SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS")).scalar_one() == 0


def before_admission(monkeypatch, act):
    """Let another process ``act`` on the queued run after this one's gate check."""
    check = run_start.check_gate_now

    def checked(engine, run_id, pipeline_id, **kwargs):
        result = check(engine, run_id, pipeline_id, **kwargs)
        with engine.begin() as conn:
            act(conn, run_id)
        return result

    monkeypatch.setattr(run_start, "check_gate_now", checked)


def only_run(db):
    """Return the one run's id, status and owner."""
    with db.engine.connect() as conn:
        return conn.execute(
            text(
                "SELECT PIPELINE_RUN_ID AS run_id, STATUS AS status, OWNER_ID AS owner "
                "FROM AUD_PIPELINES_RUN_LOG"
            )
        ).one()


def test_the_controller_drives_a_run_another_process_admitted_first(engine_db, monkeypatch, caplog):
    db = engine_db
    with db.engine.begin() as conn:
        pipeline_id = add_pipeline(conn, "P")
        run_id = transitions.create_run(conn, pipeline_id, SYSTEM_ACTOR, status=RunStatus.QUEUED)
    before_admission(monkeypatch, lambda conn, run: transitions.admit_run(conn, run, SYSTEM_ACTOR))
    ctx = OperationContext(db.engine, db.config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    supervisor = _Supervisor(ctx, threading.Event(), None)
    with caplog.at_level(logging.ERROR, "etl_craft"):
        supervisor._advance_runs()
        while supervisor.jobs:
            supervisor.advance(run_id)
    assert only_run(db)[:2] == (run_id, "SUCCESS")
    assert [record.getMessage() for record in caplog.records] == []


def test_a_run_supervised_elsewhere_names_its_supervisor_and_is_left_alone(engine_db, monkeypatch):
    db = engine_db
    with db.engine.begin() as conn:
        add_pipeline(conn, "P")

    def started_elsewhere(conn, run_id):
        transitions.admit_run(conn, run_id, SYSTEM_ACTOR)
        transitions.start_run(
            conn,
            run_id,
            SYSTEM_ACTOR,
            owner="other-host:7",
            lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )

    before_admission(monkeypatch, started_elsewhere)
    with pytest.raises(RunStateError, match="is supervised by other-host:7"):
        run_pipeline(db.engine, db.config, "P")
    assert only_run(db)[1:] == ("IN-PROGRESS", "other-host:7")


@pytest.mark.parametrize("start", [init_pipeline_run, run_pipeline])
@pytest.mark.parametrize("ending", [RunStatus.SKIPPED, RunStatus.CANCELLED])
def test_a_run_that_ended_before_admission_is_reported_as_it_ended(
    engine_db, monkeypatch, start, ending
):
    db = engine_db
    with db.engine.begin() as conn:
        add_pipeline(conn, "P")

    def ended_elsewhere(conn, run_id):
        if ending == RunStatus.SKIPPED:
            transitions.admit_run(conn, run_id, SYSTEM_ACTOR)
        transitions.finish_run(conn, run_id, ending, SYSTEM_ACTOR)

    before_admission(monkeypatch, ended_elsewhere)
    outcome = start(db.engine, db.config, "P")
    run = only_run(db)
    assert (outcome.pipeline_run_id, outcome.status) == (run.run_id, ending)
    assert f"P: pipeline_run_id={run.run_id} {ending}" in outcome.message
    assert run.status == ending


def test_a_sibling_that_ends_during_admission_leaves_the_run_queued(engine_db, monkeypatch):
    db = engine_db
    with db.engine.begin() as conn:
        pipeline_id = add_pipeline(conn, "P")
    active = runlog.fetch_exclusive_run_id

    def sibling_ends_first(conn, pipeline_id):
        sibling = active(conn, pipeline_id)
        if sibling is not None:
            transitions.finish_run(conn, sibling, RunStatus.SUCCESS, SYSTEM_ACTOR)
        return active(conn, pipeline_id)

    monkeypatch.setattr(runlog, "fetch_exclusive_run_id", sibling_ends_first)
    before_admission(monkeypatch, lambda conn, _: start_run(conn, pipeline_id))
    with pytest.raises(StaleTransitionError, match=r"found .*'status': 'QUEUED'"):
        init_pipeline_run(db.engine, db.config, "P")
    with db.engine.connect() as conn:
        # The sibling was created active, so the queued run is this one.
        assert "QUEUED" in {run.status for run in runlog.run_candidates(conn, pipeline_id)}


@pytest.mark.chaos
def test_an_initializer_and_a_driver_starting_one_run_together_finish_it_once(engine_db):
    db = engine_db
    with db.engine.begin() as conn:
        run_id = transitions.create_run(
            conn, add_pipeline(conn, "P"), SYSTEM_ACTOR, status=RunStatus.QUEUED
        )
    selector = runlog.RunSelector(run_id=run_id)
    initialized, driven = two_at_once(
        lambda: init_pipeline_run(db.engine, db.config, "P", selector=selector),
        lambda: run_pipeline(db.engine, db.config, "P", selector=selector),
        at="etl_craft.execution.run_start.check_gate_now",
    )
    assert initialized.pipeline_run_id == driven.pipeline_run_id == run_id
    assert driven.status == RunStatus.SUCCESS
    assert only_run(db)[:2] == (run_id, "SUCCESS")
