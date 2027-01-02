"""Durable event waits, evidence and atomic file consumption on both Engine DBs."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from etl_craft.core.errors import InjectedFaultError
from etl_craft.engine.repository.events import consumed_files, run_event_files
from etl_craft.execution import scheduler
from etl_craft.execution.events import check_event
from etl_craft.execution.gates import Clock
from etl_craft.execution.pipeline import run_pipeline
from etl_craft.execution.runner import run_task
from etl_craft.services.validate import validate
from fixtures.metadata import add_dependency, add_pipeline, add_task, finish_run, start_run


@pytest.fixture
def world(engine_db, tmp_path):
    config = replace(engine_db.config, config_path=tmp_path / "craft-connector.yml")
    return engine_db.engine, config


def setup(world, *, admit=True, **params):
    engine, config = world
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        task = add_task(
            conn, pipeline, "wait", "EVENT_WAIT", **{"EVENT_POLL_SECONDS": "1", **params}
        )
        run = start_run(conn, pipeline) if admit else None
    return engine, config, pipeline, task, run


def test_appearing_and_growing_files_resume_the_original_wait(world):
    engine, config, _, task, run = setup(
        world, EVENT_FILE="inbox/*.csv", EVENT_SETTLE_SECONDS="3", EVENT_TIMEOUT_MINUTES="1"
    )
    now = datetime.now(UTC)
    first = check_event(engine, config, run, task, now)
    assert first.next_check_at == now + timedelta(seconds=1)
    path = config.project_dir / "inbox" / "data.csv"
    path.parent.mkdir()
    path.write_text("first")
    assert check_event(engine, config, run, task, now + timedelta(seconds=1)).status is None
    path.write_text("first second")
    assert check_event(engine, config, run, task, now + timedelta(seconds=3)).status is None
    assert check_event(engine, config, run, task, now + timedelta(seconds=5)).status is None
    # A new call has no in-memory state from the original scheduler.
    done = check_event(engine, config, run, task, now + timedelta(seconds=6))
    assert done.status == "SUCCESS"
    with engine.connect() as conn:
        assert run_event_files(conn, run) == (str(path.resolve()),)
        log = conn.execute(
            text("SELECT LOG_SUMMARY AS task_log FROM AUD_TASK_RUNS WHERE TASK_RUN_ID=:id"),
            {"id": done.task_run_id},
        ).scalar_one()
        assert json.loads(log.removeprefix("EVENT_EVIDENCE = ")) == {
            "files": [
                {"path": str(path.resolve()), "size": 12, "mtime_ns": path.stat().st_mtime_ns}
            ]
        }
        wait = conn.execute(
            text(
                "SELECT FIRST_CHECKED_AT AS first_check_at, WAIT_UNTIL AS wait_until "
                "FROM SYS_GATE_WAITS WHERE WAIT_TYPE='EVENT'"
            )
        ).one()
        assert str(wait.first_check_at).startswith(now.strftime("%Y-%m-%d %H:%M:%S"))
        assert (
            conn.execute(
                text(
                    "SELECT count(*) FROM AUD_TASK_ATTEMPTS "
                    "WHERE STATUS IN ('QUEUED','CLAIMED','RUNNING')"
                )
            ).scalar_one()
            == 0
        )


def test_consumed_path_does_not_match_in_later_run_even_if_rewritten(world):
    engine, config, pipeline, task, run = setup(world, EVENT_FILE="*.csv", EVENT_SETTLE_SECONDS="0")
    path = config.project_dir / "data.csv"
    path.write_text("one")
    now = datetime.now(UTC)
    assert check_event(engine, config, run, task, now).status == "SUCCESS"
    with engine.begin() as conn:
        finish_run(conn, run)
        second = start_run(conn, pipeline)
    path.write_text("two")
    assert check_event(engine, config, second, task, now).next_check_at is not None


@pytest.mark.parametrize("policy,status", [("FAIL", "FAILED"), ("SKIP", "SKIPPED")])
def test_timeout_keeps_budget_across_restart_and_records_outcome(world, policy, status):
    engine, config, _, task, run = setup(
        world, EVENT_FILE="absent", EVENT_TIMEOUT_MINUTES="0.05", EVENT_ON_TIMEOUT=policy
    )
    now = datetime.now(UTC)
    assert check_event(engine, config, run, task, now).next_check_at
    assert check_event(engine, config, run, task, now + timedelta(seconds=1)).next_check_at
    result = check_event(engine, config, run, task, now + timedelta(seconds=3))
    assert result.status == status
    assert "timed out after 0.05 minutes" in result.message
    with engine.connect() as conn:
        assert consumed_files(conn, task) == set()


def test_evidence_and_consumption_rollback_with_outcome(world, monkeypatch):
    engine, config, _, task, run = setup(world, EVENT_FILE="*.csv", EVENT_SETTLE_SECONDS="0")
    (config.project_dir / "data.csv").write_text("data")
    monkeypatch.setenv("ETL_CRAFT_FAULT", "event.after_evidence")
    with pytest.raises(InjectedFaultError):
        check_event(engine, config, run, task, datetime.now(UTC))
    with engine.connect() as conn:
        assert consumed_files(conn, task) == set()
        assert run_event_files(conn, run) == ()
        assert conn.execute(text("SELECT count(*) FROM AUD_TASK_ATTEMPTS")).scalar_one() == 0
    monkeypatch.delenv("ETL_CRAFT_FAULT")
    assert check_event(engine, config, run, task, datetime.now(UTC)).status == "SUCCESS"


@pytest.mark.parametrize("table", ["AUD_TASK_EVENTS", "AUD_CONSUMED_FILES"])
def test_evidence_and_consumption_are_immutable(world, table):
    engine, config, _, task, run = setup(world, EVENT_FILE="*.csv", EVENT_SETTLE_SECONDS="0")
    (config.project_dir / "data.csv").write_text("data")
    check_event(engine, config, run, task, datetime.now(UTC))
    with pytest.raises(DBAPIError), engine.begin() as conn:
        conn.execute(text(f"DELETE FROM {table}"))


def test_task_command_returns_waiting_without_attempt(world):
    engine, config, _, _, run = setup(world, EVENT_FILE="absent")
    outcome = run_task(engine, config, "P", "wait")
    assert outcome.waiting and outcome.status == "IN_PROGRESS"
    with engine.connect() as conn:
        assert run_event_files(conn, run) == ()
        assert conn.execute(text("SELECT count(*) FROM AUD_TASK_ATTEMPTS")).scalar_one() == 0


def test_validation_uses_the_runtime_condition_checks(world):
    engine, config, _, _, _ = setup(world, EVENT_FILE="*.csv", EVENT_SQL="DELETE FROM source")
    report = validate(engine, config, "P")
    assert report.failed
    assert any("exactly one" in finding.message for finding in report.findings)


def test_pipeline_releases_downstream_scripts_and_sql(world):
    engine, config, pipeline, task, _ = setup(
        world, admit=False, EVENT_FILE="*.csv", EVENT_SETTLE_SECONDS="0"
    )
    folder = config.project_dir / "python_scripts"
    folder.mkdir()
    (folder / "consume.py").write_text(
        "from pathlib import Path\n"
        "from etl_craft.scripting import ScriptResult\n"
        "def run(task):\n"
        "    assert task.input_params['files'] == list(task.event_files)\n"
        "    value = Path(task.event_files[0]).read_text()\n"
        "    Path(task.config.project_dir / 'received').write_text(value)\n"
        "    return ScriptResult(row_count=1)\n"
    )
    import yaml

    from etl_craft.config import load_config

    raw = {
        "Secrets": {"Source_type": "ENVIRONMENT"},
        "Orchestration": {"Project": "default"},
        "Engine": {
            "dev": {
                "Jdbc_url": config.engine.jdbc_url,
                "Schema": config.engine.schema or "main",
                "User": config.engine.user,
                "Auth_mode": config.engine.auth_mode,
            }
        },
    }
    if config.engine.secret_var:
        raw["Engine"]["dev"]["Secret"] = config.engine.secret_var
    config.config_path.write_text(yaml.safe_dump(raw, sort_keys=False))
    config = load_config(config.config_path)
    with engine.begin() as conn:
        downstream = add_task(
            conn,
            pipeline,
            "consume",
            "PYTHON",
            SCRIPT_FILE="python_scripts/consume.py",
            INPUT_PARAMS='{"files":"$$event_files"}',
        )
        add_dependency(conn, pipeline, downstream, task)
        start_run(conn, pipeline)
    arrived = False

    def arrive(seconds):
        nonlocal arrived
        if not arrived:
            (config.project_dir / "data.csv").write_text("trigger")
            arrived = True

    outcome = run_pipeline(engine, config, "P", clock=Clock(sleep=arrive))
    assert outcome.status == "SUCCESS"
    assert (config.project_dir / "received").read_text() == "trigger"


def test_scheduler_checks_events_with_no_available_worker_and_resumes(world):
    from etl_craft.core.graph import build_graph
    from etl_craft.engine.repository.dependencies import fetch_pipeline_graph
    from etl_craft.execution.attempt_types import ChildOptions
    from etl_craft.execution.pools import Capacity
    from etl_craft.execution.scheduler import Scheduler

    engine, config, pipeline, task, run = setup(world, EVENT_FILE="*.csv", EVENT_SETTLE_SECONDS="0")
    now = datetime.now(UTC)
    with engine.connect() as conn:
        data = fetch_pipeline_graph(conn, pipeline)
    graph = build_graph(data.tasks, data.same_pipeline_edges)

    class FullPool:
        def capacity(self):
            return Capacity({"PYTHON": 1, "WAREHOUSE": 1}, {"PYTHON": 0, "WAREHOUSE": 0})

        def submit(self, spec):
            pytest.fail("an event wait must never submit to an agent")

    def scheduler():
        return Scheduler(
            engine,
            config,
            "P",
            pipeline,
            run,
            {task: "wait"},
            graph,
            force=False,
            clock=Clock(now=lambda: now),
            child=ChildOptions(),
            pool=FullPool(),
            paused=lambda: False,
            settle=lambda *_: [],
        )

    initial = scheduler()
    try:
        assert not initial.step()
    finally:
        initial.close()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM AUD_TASK_ATTEMPTS")).scalar_one() == 0
    (config.project_dir / "ready.csv").write_text("ready")
    now += timedelta(seconds=1)
    restarted = scheduler()
    assert not restarted.step()
    assert restarted.step()
    restarted.close()
    with engine.connect() as conn:
        assert run_event_files(conn, run) == (str(config.project_dir / "ready.csv"),)


@pytest.mark.parametrize("policy,expected", [("FAIL", "FAILED"), ("SKIP", "SKIPPED")])
def test_timeout_dependents_follow_normal_conditions(world, policy, expected):
    from etl_craft.engine import runlog
    from etl_craft.execution.pools import Capacity

    engine, config, pipeline, task, run = setup(
        world, admit=False, EVENT_FILE="absent", EVENT_TIMEOUT_MINUTES="0", EVENT_ON_TIMEOUT=policy
    )
    with engine.begin() as conn:
        success = add_task(
            conn,
            pipeline,
            "success",
            "EVENT_WAIT",
            EVENT_FILE="absent",
            EVENT_TIMEOUT_MINUTES="0",
            EVENT_ON_TIMEOUT="SKIP",
        )
        failure = add_task(
            conn,
            pipeline,
            "failure",
            "EVENT_WAIT",
            EVENT_FILE="absent",
            EVENT_TIMEOUT_MINUTES="0",
            EVENT_ON_TIMEOUT="SKIP",
        )
        always = add_task(
            conn,
            pipeline,
            "always",
            "EVENT_WAIT",
            EVENT_FILE="absent",
            EVENT_TIMEOUT_MINUTES="0",
            EVENT_ON_TIMEOUT="SKIP",
        )
        add_dependency(conn, pipeline, success, task, "SUCCESS")
        add_dependency(conn, pipeline, failure, task, "FAILURE")
        add_dependency(conn, pipeline, always, task, "ALWAYS")
        run = start_run(conn, pipeline)

    class Pool:
        def capacity(self):
            return Capacity({"PYTHON": 1, "WAREHOUSE": 1}, {"PYTHON": 0, "WAREHOUSE": 0})

        def submit(self, spec):
            pytest.fail("event waits never use an agent")

    outcome = run_pipeline(engine, config, "P", pool=Pool())
    assert outcome.status == expected
    with engine.connect() as conn:
        state = runlog.fetch_run_state(conn, run, (task, success, failure, always))
        assert state[task].status == expected
        assert state[success].status == "SKIPPED"
        assert state[always].status == "SKIPPED"
        messages = dict(
            conn.execute(
                text(
                    "SELECT TASK_ID AS task_id, ERROR_MESSAGE AS error_message "
                    "FROM AUD_TASK_RUNS WHERE PIPELINE_RUN_ID=:run"
                ),
                {"run": run},
            ).all()
        )
        assert "timed out" in messages[always]
        assert "timed out" not in messages[success]
        if policy == "FAIL":
            assert state[failure].status == "SKIPPED"
            assert "timed out" in messages[failure]
        else:
            assert "timed out" not in messages[failure]


def test_concurrent_checks_commit_one_success_and_one_consumption(world):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    engine, config, _, task, run = setup(world, EVENT_FILE="*.csv", EVENT_SETTLE_SECONDS="0")
    (config.project_dir / "ready.csv").write_text("ready")
    now = datetime.now(UTC)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(copy_context().run, check_event, engine, config, run, task, now)
            for _ in range(2)
        ]
        results = [future.result() for future in futures]
    assert all(result.status == "SUCCESS" or result.next_check_at for result in results)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM AUD_TASK_EVENTS")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM AUD_CONSUMED_FILES")).scalar_one() == 1
        assert conn.execute(text("SELECT count(*) FROM AUD_TASK_ATTEMPTS")).scalar_one() == 1


def test_cancellation_during_probe_cannot_commit_evidence_or_consumption(world, monkeypatch):
    from etl_craft.core.actor import current_actor
    from etl_craft.core.errors import StaleTransitionError
    from etl_craft.engine import transitions
    from etl_craft.execution import events

    engine, config, _, task, run = setup(world, EVENT_FILE="*.csv", EVENT_SETTLE_SECONDS="0")
    path = config.project_dir / "ready.csv"
    path.write_text("ready")
    original = events.probe

    def cancel_after_probe(*args):
        result = original(*args)
        with engine.begin() as conn:
            transitions.finish_run(conn, run, "CANCELLED", current_actor())
        return result

    monkeypatch.setattr(events, "probe", cancel_after_probe)
    with pytest.raises(StaleTransitionError, match="IN_PROGRESS"):
        check_event(engine, config, run, task, datetime.now(UTC))
    with engine.connect() as conn:
        assert consumed_files(conn, task) == set()
        assert run_event_files(conn, run) == ()
        assert conn.execute(text("SELECT count(*) FROM AUD_TASK_ATTEMPTS")).scalar_one() == 0


def test_absolute_glob_deduplicates_symbolic_link_aliases(world):
    engine, config = world
    path = config.project_dir / "ready.csv"
    path.write_text("ready")
    (config.project_dir / "alias.csv").symlink_to(path)
    engine, config, _, task, run = setup(
        world, EVENT_FILE=str(config.project_dir / "*.csv"), EVENT_SETTLE_SECONDS="0"
    )
    assert check_event(engine, config, run, task, datetime.now(UTC)).status == "SUCCESS"
    with engine.connect() as conn:
        assert run_event_files(conn, run) == (str(path),)
        assert consumed_files(conn, task) == {str(path)}


def test_validation_refuses_has_data_on_an_event_wait(world):
    engine, config, pipeline, task, _ = setup(world, EVENT_FILE="*.csv")
    with engine.begin() as conn:
        downstream = add_task(conn, pipeline, "later", "EVENT_WAIT", EVENT_FILE="later.csv")
        add_dependency(conn, pipeline, downstream, task, "HAS_DATA")
    report = validate(engine, config, "P")
    assert report.failed
    assert any(
        "EVENT_WAIT task and reports no target rows" in finding.message
        for finding in report.findings
    )


def test_sql_probe_and_evidence_use_either_engine_db(world):
    from etl_craft.config import ConnectionProfile

    engine, config, _, task, run = setup(world, EVENT_SQL="SELECT 1 AS ready")
    config = replace(
        config,
        warehouse=ConnectionProfile(
            "WAREHOUSE", "test", "jdbc:duckdb:warehouse.duckdb", "", "NONE"
        ),
    )
    result = check_event(engine, config, run, task, datetime.now(UTC))
    assert result.status == "SUCCESS"
    with engine.connect() as conn:
        evidence = conn.execute(
            text("SELECT EVENT_DETAILS FROM AUD_TASK_EVENTS WHERE TASK_RUN_ID=:id"),
            {"id": result.task_run_id},
        ).scalar_one()
    assert json.loads(evidence) == {"row": {"ready": 1}}


def test_indefinite_wait_survives_restart_without_resetting_to_finite_timeout(world):
    engine, config, _, task, run = setup(
        world,
        EVENT_FILE="inbox/*.csv",
        EVENT_TIMEOUT_MINUTES="NONE",
        EVENT_POLL_SECONDS="60",
        EVENT_SETTLE_SECONDS="0",
    )
    now = datetime.now(UTC)
    assert check_event(engine, config, run, task, now).next_check_at == now + timedelta(seconds=60)
    with engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT WAIT_UNTIL FROM SYS_GATE_WAITS WHERE WAIT_TYPE='EVENT'")
            ).scalar_one()
            is None
        )
    years_later = now + timedelta(days=3650)
    assert check_event(engine, config, run, task, years_later).status is None
    path = config.project_dir / "inbox" / "arrived.csv"
    path.parent.mkdir()
    path.write_text("ready")
    # Notification and restart checks may precede the durable fallback scan.
    assert check_event(engine, config, run, task, years_later, force_check=True).status == "SUCCESS"


def test_scheduler_caches_idle_wait_and_notification_bypasses_fallback(world, monkeypatch):
    from etl_craft.core.graph import build_graph
    from etl_craft.engine.repository.dependencies import fetch_pipeline_graph
    from etl_craft.execution.attempt_types import ChildOptions
    from etl_craft.execution.scheduler import Scheduler
    from etl_craft.handlers.event_wait import probe

    engine, config, pipeline, task, run = setup(
        world,
        EVENT_FILE="*.csv",
        EVENT_SETTLE_SECONDS="0",
        EVENT_POLL_SECONDS="60",
        EVENT_TIMEOUT_MINUTES="NONE",
    )
    with engine.connect() as conn:
        data = fetch_pipeline_graph(conn, pipeline)
    probes = []

    def counted(*args):
        probes.append(1)
        return probe(*args)

    monkeypatch.setattr("etl_craft.execution.events.probe", counted)
    scheduler = Scheduler(
        engine,
        config,
        "P",
        pipeline,
        run,
        {task: "wait"},
        build_graph(data.tasks, data.same_pipeline_edges),
        force=False,
        clock=Clock(),
        child=ChildOptions(),
        pool=None,
        paused=lambda: False,
        settle=lambda *_: [],
    )
    try:
        assert not scheduler.step()
        for _ in range(3):
            assert not scheduler.step()
        assert len(probes) == 1
        (config.project_dir / "arrived.csv").write_text("ready")
        assert scheduler.file_events.changes[task].wait(5)
        assert not scheduler.step()
        assert scheduler.step()
        assert len(probes) == 2
        with engine.connect() as conn:
            assert run_event_files(conn, run) == (str(config.project_dir / "arrived.csv"),)
    finally:
        scheduler.close()


def test_a_full_refresh_does_not_wait_for_a_delivery_and_consumes_nothing(world):
    from etl_craft.core.actor import SYSTEM_ACTOR
    from etl_craft.core.full_refresh import FullRefresh
    from etl_craft.engine.repository.pipelines import selected_project
    from etl_craft.engine.run_creation import RunCreation, create
    from etl_craft.execution.events import REFRESHED
    from fixtures.metadata import pipeline_project_id

    engine, config, pipeline, task, run = setup(world, EVENT_FILE="inbox/*.csv")
    now = datetime.now(UTC)
    # An ordinary run keeps waiting: nothing has arrived.
    assert check_event(engine, config, run, task, now).next_check_at is not None
    with engine.begin() as conn:
        finish_run(conn, run)
        with selected_project(pipeline_project_id(conn, pipeline)):
            refresh = create(
                conn,
                pipeline,
                SYSTEM_ACTOR,
                RunCreation(run_key="full-refresh:test", full_refresh=FullRefresh(None, ())),
            )
    checked = check_event(engine, config, refresh, task, now)
    assert checked.status == "SUCCESS" and checked.message == REFRESHED
    with engine.connect() as conn:
        assert not run_event_files(conn, refresh)


def test_the_time_a_run_spends_waiting_for_a_delivery_is_reported_apart(world):
    from etl_craft.core.actor import SYSTEM_ACTOR, Actor, ActorKind, acting_as
    from etl_craft.core.enums import ActionName, ApiRole
    from etl_craft.services.operations.context import OperationContext
    from fixtures.actions import act

    engine, config, _, task, run = setup(
        world, EVENT_FILE="inbox/*.csv", EVENT_SETTLE_SECONDS="0", EVENT_TIMEOUT_MINUTES="NONE"
    )
    now = datetime.now(UTC)
    assert check_event(engine, config, run, task, now - timedelta(hours=1)).next_check_at
    (config.project_dir / "inbox").mkdir()
    (config.project_dir / "inbox" / "a.csv").write_text("1")
    assert check_event(engine, config, run, task, now, force_check=True).status == "SUCCESS"
    admin = OperationContext(engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    [entry] = act(admin, ActionName.HISTORY, pipeline_code="P", all=True, limit=5).entries
    assert 3590 <= entry.waited_seconds <= 3700, entry.waited_seconds
    with acting_as(Actor("owner", ActorKind.USER)), engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_PIPELINE_RUNS SET STARTED_AT=:at WHERE PIPELINE_RUN_ID=:r"),
            {"at": now - timedelta(hours=1), "r": run},
        )
        finish_run(conn, run)
    # Insights durations leave the wait out: the run took an hour, but worked for seconds.
    insight = act(admin, ActionName.INSIGHTS).total
    assert insight.longest_seconds is not None and insight.longest_seconds < 600


def test_event_wait_can_poll_past_the_dependency_budget(world):
    engine, config, _, task, run = setup(world, EVENT_FILE="*.csv", EVENT_SETTLE_SECONDS="0")
    now = datetime.now(UTC)
    for look in range(32):
        observed = check_event(engine, config, run, task, now + timedelta(seconds=look))
        assert observed.next_check_at == now + timedelta(seconds=look + 1)

    with engine.connect() as conn:
        wait = conn.execute(
            text(
                "SELECT CHECK_COUNT AS looks FROM SYS_GATE_WAITS WHERE PIPELINE_RUN_ID=:run "
                "AND TASK_ID=:task AND WAIT_TYPE='EVENT'"
            ),
            {"run": run, "task": task},
        ).one()
        assert wait.looks == 32

    path = config.project_dir / "arrival.csv"
    path.write_text("trigger")
    outcome = check_event(engine, config, run, task, now + timedelta(seconds=32))
    assert outcome.status == "SUCCESS"
    with engine.connect() as conn:
        assert run_event_files(conn, run) == (str(path.resolve()),)


def test_dependency_gate_cannot_exceed_its_look_budget(world):
    from etl_craft.engine.queries import statement

    engine, _, _, _, run = setup(world)
    now = datetime.now(UTC)
    wait = {
        "pipeline_run_id": run,
        "task_id": None,
        "first_check_at": now,
        "next_check_at": now,
        "looks": 30,
        "wait_until": now + timedelta(minutes=1),
    }
    with engine.begin() as conn:
        conn.execute(statement(conn, "save_gate_wait"), wait)
    with pytest.raises(DBAPIError, match="ck_gate_wait_looks"), engine.begin() as conn:
        conn.execute(statement(conn, "save_gate_wait"), {**wait, "looks": 31})


def test_rejected_event_wait_statement_ends_the_run_once(world, monkeypatch):
    engine, config, _, task, run = setup(world, EVENT_FILE="absent")
    checks = []

    def fail(*args, **kwargs):
        checks.append(task)
        raise IntegrityError(None, None, Exception("violates check constraint ck_wait_test"))

    monkeypatch.setattr(scheduler, "check_event", fail)
    outcome = run_pipeline(engine, config, "P")
    assert outcome.status == "FAILED"
    assert checks == [task]
    assert f"pipeline_run_id={run} task=wait" in outcome.message
    assert "checking an event wait" in outcome.message
    assert "ck_wait_test" in outcome.message
    assert "recover the run after upgrading" in outcome.message
    with engine.connect() as conn:
        status = conn.execute(
            text("SELECT STATUS AS status FROM AUD_PIPELINE_RUNS WHERE PIPELINE_RUN_ID=:run"),
            {"run": run},
        ).one()
        assert status.status == "FAILED"
        result = conn.execute(
            text(
                "SELECT STATUS AS status, ERROR_MESSAGE AS error_message FROM AUD_TASK_RUNS "
                "WHERE PIPELINE_RUN_ID=:run AND TASK_ID=:task"
            ),
            {"run": run, "task": task},
        ).one()
        assert result.status == "FAILED"
        assert result.error_message == outcome.message
