"""Real process admission and recovery across independent command invocations."""

import contextvars
import signal
import time
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from etl_craft.core.errors import ConfigurationError, ExitCode, StaleTransitionError
from etl_craft.execution.attempt_types import ChildOptions
from etl_craft.handlers.resources import LocalLocker
from etl_craft.warehouse.connection import open_warehouse
from fixtures.metadata import add_dependency, add_pipeline, add_source_column, add_task

pytestmark = pytest.mark.chaos


def install_writer(project, *, hold=False):
    """Write once per task run and optionally wait for an explicit test release."""
    waiting = (
        f"    Path({str(project.config.project_dir / 'ready')!r}).touch()\n"
        f"    while not Path({str(project.config.project_dir / 'release')!r}).exists():\n"
        "        time.sleep(0.02)\n"
        if hold
        else ""
    )
    (project.config.python_scripts_dir / "load.py").write_text(
        "from pathlib import Path\nimport time\n"
        "from sqlalchemy import text\nfrom etl_craft.scripting import ScriptResult\n"
        "def run(task):\n"
        + waiting
        + "    with task.warehouse() as engine, engine.begin() as conn:\n"
        "        conn.execute(text('CREATE TABLE IF NOT EXISTS proof "
        "(pipeline_id BIGINT, pipeline_run_id BIGINT, task_run_id BIGINT)'))\n"
        "        conn.execute(text('INSERT INTO proof SELECT :pipeline_id, :pipeline_run_id, "
        ":task_run_id WHERE NOT EXISTS (SELECT 1 FROM proof WHERE task_run_id=:task_run_id)'), "
        "{'pipeline_id':task.pipeline_id,'pipeline_run_id':task.pipeline_run_id,"
        "'task_run_id':task.task_run_id})\n"
        "    return ScriptResult(1)\n"
    )

    code, output = project.run("deploy")
    assert code == 0, output


def assert_complete(project):
    """Require one successful execution and matching warehouse provenance."""
    with project.engine.connect() as conn:
        run = conn.execute(
            text(
                "SELECT PIPELINE_RUN_ID AS pipeline_run_id, STATUS AS status "
                "FROM AUD_PIPELINES_RUN_LOG"
            )
        ).one()
        task = conn.execute(
            text("SELECT TASK_RUN_ID AS task_run_id, STATUS AS status FROM AUD_TASK_RUN_LOG")
        ).one()
        attempts = (
            conn.execute(text("SELECT STATUS FROM AUD_TASK_ATTEMPTS ORDER BY ATTEMPT_NUMBER"))
            .scalars()
            .all()
        )
    assert run.status == task.status == "SUCCESS"
    assert attempts[-1] == "SUCCESS"
    assert not set(attempts) & {"QUEUED", "CLAIMED", "RUNNING"}
    with (
        open_warehouse(project.config, LocalLocker(project.engine, project.config)) as warehouse,
        warehouse.connect() as conn,
    ):
        assert conn.execute(text("SELECT * FROM proof")).all() == [
            (project.pipeline_id, run.pipeline_run_id, task.task_run_id)
        ]


@pytest.mark.parametrize(
    "point",
    [
        "pipeline.after_insert",
        "runner.after_timeout",
        "runner.after_bind",
        "supervisor.after_mkdir",
        "supervisor.after_popen",
    ],
)
def test_parent_hard_exit_at_startup_reconciles_before_retry(cli_project, point):
    project = cli_project
    install_writer(project)
    code, output = project.run(
        "run", "--reason", "test requested run", "--pipeline-code", "P", fault=point + ":kill"
    )
    assert code == 137, output
    # Advance abandoned leases rather than waiting a minute for each fault case.
    with project.engine.begin() as conn:
        past = datetime.now(UTC) - timedelta(seconds=1)
        conn.execute(text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past"), {"past": past})
        conn.execute(
            text("UPDATE AUD_PIPELINES_RUN_LOG SET LEASE_EXPIRES_AT=:past"), {"past": past}
        )
    code, output = project.run("run", "--reason", "test requested run", "--pipeline-code", "P")
    assert code == 0, output
    assert_complete(project)


def test_a_supervisor_killed_while_a_task_waits_for_capacity_is_resumed(cli_project):
    """Nobody holds the queued attempt then, so it must not hold the run or be left out of it."""
    project = cli_project
    install_writer(project, hold=True)
    with project.engine.begin() as conn:
        add_task(
            conn, project.pipeline_id, "waiting", "PYTHON", SCRIPT_FILE="python_scripts/load.py"
        )
        conn.execute(text("UPDATE CFG_PIPELINES SET MAX_PARALLEL_TASKS=1"))
    code, output = project.run("deploy")
    assert code == 0, output
    run = ("run", "--reason", "test requested run", "--pipeline-code", "P")
    first = project.start(*run)
    for status in ("RUNNING", "QUEUED"):
        project.wait_for(
            f"SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS WHERE STATUS='{status}'",
            expected=1,
            timeout=30,
        )
    first.descendants()
    first.signal(signal.SIGKILL)
    assert first.wait() == -signal.SIGKILL
    (project.config.project_dir / "release").touch()
    with project.engine.begin() as conn:
        past = datetime.now(UTC) - timedelta(seconds=1)
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past WHERE STATUS='RUNNING'"),
            {"past": past},
        )
        conn.execute(
            text("UPDATE AUD_PIPELINES_RUN_LOG SET LEASE_EXPIRES_AT=:past"), {"past": past}
        )
    code, output = project.run(*run)
    assert code == 0, output
    with project.engine.connect() as conn:
        assert conn.execute(text("SELECT STATUS FROM AUD_PIPELINES_RUN_LOG")).scalars().all() == [
            "SUCCESS"
        ]
        tries = conn.execute(
            text(
                "SELECT STATUS FROM AUD_TASK_ATTEMPTS "
                "ORDER BY CASE STATUS WHEN 'LOST' THEN 0 ELSE 1 END"
            )
        ).scalars()
        assert tries.all() == ["LOST", "SUCCESS", "SUCCESS"]


@pytest.mark.parametrize("committed", [False, True])
def test_a_connection_lost_while_admitting_a_task_repeats_the_step(
    cli_project, monkeypatch, committed
):
    from etl_craft.execution import scheduler
    from etl_craft.execution.pipeline import run_pipeline

    project = cli_project
    install_writer(project)
    admit, lost = scheduler.admit_attempt, []

    def losing_the_first(*args, **kwargs):
        if lost:
            return admit(*args, **kwargs)
        lost.append(True)
        if committed:
            admit(*args, **kwargs)
        raise OperationalError("COMMIT", {}, Exception("server closed the connection unexpectedly"))

    monkeypatch.setattr(scheduler, "admit_attempt", losing_the_first)
    outcome = run_pipeline(project.engine, project.config, "P")
    assert outcome.status == "SUCCESS", outcome.message
    assert_complete(project)
    with project.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS")).scalar_one() == 1


@pytest.mark.parametrize("refusal", [StaleTransitionError, ConfigurationError])
def test_an_attempt_another_process_has_just_queued_is_left_to_run(
    cli_project, monkeypatch, refusal
):
    from etl_craft.execution import scheduler
    from etl_craft.execution.pipeline import run_pipeline

    project = cli_project
    install_writer(project)
    admit, theirs = scheduler.admit_attempt, []

    def losing_the_first(*args, **kwargs):
        spec = admit(*args, **kwargs)
        if not theirs:
            theirs.append(spec.attempt_id)
            raise refusal(f"task row_id={spec.task_run_id}: could not be admitted")
        return spec

    monkeypatch.setattr(scheduler, "admit_attempt", losing_the_first)
    outcome = run_pipeline(project.engine, project.config, "P")
    assert outcome.status == "SUCCESS", outcome.message
    assert_complete(project)
    with project.engine.connect() as conn:
        assert conn.execute(text("SELECT ATTEMPT_ID FROM AUD_TASK_ATTEMPTS")).scalars().all() == (
            theirs
        )


@pytest.mark.parametrize("waiting", [False, True])
def test_a_task_another_process_ends_before_its_admission_is_not_run_again(
    cli_project, monkeypatch, waiting
):
    """The scheduler reads the run, and another process runs the task before it is admitted."""
    from etl_craft.execution import scheduler
    from etl_craft.execution.pipeline import run_pipeline
    from etl_craft.execution.runner import execute_attempt

    project = cli_project
    install_writer(project)
    admit, theirs = scheduler.admit_attempt, []

    def admitting_late(engine, config, task):
        if not theirs:
            theirs.append(admit(engine, config, task))
            if waiting:  # The scheduler's next step reads the run while their attempt waits.
                raise OperationalError("COMMIT", {}, Exception("server closed the connection"))
        assert execute_attempt(engine, config, theirs[0], ChildOptions()).status == "SUCCESS"
        return admit(engine, config, task)

    monkeypatch.setattr(scheduler, "admit_attempt", admitting_late)
    outcome = run_pipeline(project.engine, project.config, "P")
    assert outcome.status == "SUCCESS", outcome.message
    with project.engine.connect() as conn:
        assert conn.execute(text("SELECT STATUS FROM AUD_TASK_ATTEMPTS")).scalars().all() == [
            "SUCCESS"
        ]


@pytest.mark.parametrize("action", ["SCD1_MERGE", "SCD2_MERGE"])
def test_a_merge_lost_after_its_commit_still_hands_on_its_rows(cli_project, action):
    """Its rows are in the target, so the next try reports them and a HAS_DATA task still runs."""
    project = cli_project
    with (
        open_warehouse(project.config, LocalLocker(project.engine, project.config)) as warehouse,
        warehouse.begin() as conn,
    ):
        conn.execute(text("CREATE TABLE source AS SELECT 1 AS id, 'Ann' AS name"))
    with project.engine.begin() as conn:
        pipeline = add_pipeline(conn, "SALES")
        for position, (name, kind) in enumerate((("id", "INTEGER"), ("name", "VARCHAR")), 1):
            add_source_column(conn, "main.people", name, kind, position)
        merge = {
            "TARGET_OBJECT": "main.people",
            "SELECT_QUERY": "SELECT id, name FROM main.source",
            "MERGE_KEY": "id",
            "MERGE_COMPARE_COLUMNS": "name",
        }
        setup = add_task(
            conn, pipeline, "setup", SQL_ACTION="SETUP_TABLE", TARGET_OBJECT="main.people"
        )
        load = add_task(conn, pipeline, "merge_people", SQL_ACTION=action, RETRIES="0", **merge)
        publish = add_task(
            conn,
            pipeline,
            "publish",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT="main.published",
            SELECT_QUERY="SELECT id, name FROM main.people",
        )
        add_dependency(conn, pipeline, load, setup)
        add_dependency(conn, pipeline, publish, load, "HAS_DATA")
    code, output = project.run("deploy")
    assert code == 0, output
    run = ("run", "--reason", "test requested run", "--pipeline-code", "SALES")
    fault = f"sql.{action[:4].lower()}.after_commit:kill"
    code, output = project.run(*run, fault=fault)
    assert code != 0, output
    with project.engine.connect() as conn:
        run_id = conn.execute(
            text("SELECT PIPELINE_RUN_ID AS run_id FROM AUD_PIPELINES_RUN_LOG")
        ).scalar_one()
    for step in (["--recover"], []):
        code, output = project.run(*run, "--run-id", str(run_id), *step)
        assert code == 0, output
    with project.engine.connect() as conn:
        tasks = {
            row.code: row
            for row in conn.execute(
                text(
                    "SELECT t.TASK_CODE AS code, l.STATUS AS status, l.INSERT_COUNT AS inserted, "
                    "l.ROWS_WRITTEN AS written, l.ATTEMPT_COUNT AS attempts "
                    "FROM AUD_TASK_RUN_LOG l JOIN CFG_TASKS t ON t.TASK_ID=l.TASK_ID"
                )
            )
        }
    recovered = tasks["merge_people"]
    assert (recovered.status, recovered.attempts) == ("SUCCESS", 2)
    assert (recovered.inserted, recovered.written) == (1, 1)
    assert tasks["publish"].status == "SUCCESS"


def test_duplicate_task_delivery_executes_one_attempt(cli_project):
    project = cli_project
    install_writer(project, hold=True)
    identity = ("--run-key", "delivery")
    assert (
        project.run(
            "run",
            "--reason",
            "test requested run",
            "--pipeline-code",
            "P",
            "--init-only",
            *identity,
        )[0]
        == 0
    )
    arguments = (
        "run",
        "--reason",
        "test requested run",
        "--pipeline-code",
        "P",
        "--task-code",
        "load",
        *identity,
    )
    first = project.start(*arguments)
    try:
        project.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected="RUNNING", timeout=30)
        second = project.start(*arguments)
        assert second.wait() == ExitCode.INCOMPLETE, second.output
        assert "already IN-PROGRESS" in second.output
        with project.engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS")).scalar_one() == 1
        (project.config.project_dir / "release").touch()
        assert first.wait() == 0, first.output
        code, output = project.run(
            "run", "--reason", "test requested run", "--pipeline-code", "P", *identity
        )
        assert code == 0, output
        assert_complete(project)
    finally:
        (project.config.project_dir / "release").touch()
        first.close()


def test_three_pipeline_callers_waiting_on_a_repair_admit_one_supervisor(cli_project):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from etl_craft.config import load_config
    from etl_craft.core.actor import current_actor
    from etl_craft.core.errors import RunStateError
    from etl_craft.engine import transitions as tr
    from etl_craft.engine.runlog import RunSelector
    from etl_craft.execution.gates import Clock
    from etl_craft.execution.pipeline import run_pipeline
    from fixtures.metadata import add_pipeline, add_pipeline_dependency, upstream_run

    project = cli_project
    install_writer(project, hold=True)
    with project.engine.begin() as conn:
        upstream = add_pipeline(conn, "UP")
        run, _ = upstream_run(conn, upstream, {})
        tr.reopen_run(conn, run, current_actor(), reason="repair while consumers wait")
        add_pipeline_dependency(conn, project.pipeline_id, upstream)
    code, output = project.run("deploy")
    assert code == 0, output
    with project.engine.begin() as conn:
        downstream_run = tr.create_run(conn, project.pipeline_id, current_actor(), status="QUEUED")
    waiting = Barrier(4, timeout=30)

    def wait(seconds):
        if not (project.config.project_dir / "repaired").exists():
            waiting.wait()
            while not (project.config.project_dir / "repaired").exists():
                time.sleep(0.01)
        else:
            time.sleep(min(seconds, 0.01))

    def execute():
        try:
            return run_pipeline(
                project.engine,
                load_config(project.config.config_path),
                "P",
                clock=Clock(sleep=wait),
                selector=RunSelector(run_id=downstream_run),
            )
        except RunStateError as error:
            return error

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(contextvars.copy_context().run, execute) for _ in range(3)]
        try:
            waiting.wait()
            with project.engine.begin() as conn:
                tr.finish_run(conn, run, "SUCCESS", current_actor())
            (project.config.project_dir / "repaired").touch()
            project.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected="RUNNING", timeout=30)
            deadline = time.monotonic() + 30
            while sum(f.done() for f in futures) < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
            assert sum(f.done() for f in futures) == 2
            with project.engine.connect() as conn:
                assert (
                    conn.execute(
                        text("SELECT COUNT(*) FROM AUD_PIPELINES_RUN_LOG WHERE PIPELINE_ID=:id"),
                        {"id": project.pipeline_id},
                    ).scalar_one()
                    == 1
                )
                assert (
                    conn.execute(text("SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS")).scalar_one() == 1
                )
            (project.config.project_dir / "release").touch()
            outcomes = [f.result(timeout=30) for f in futures]
            assert sum(isinstance(result, RunStateError) for result in outcomes) == 2
            assert [r.status for r in outcomes if not isinstance(r, RunStateError)] == ["SUCCESS"]
            with project.engine.connect() as conn:
                assert conn.execute(
                    text("SELECT CONSUMED_REVISION FROM AUD_DEPENDENCY_CONSUMPTION")
                ).scalars().all() == [2]
                assert conn.execute(
                    text("SELECT STATUS FROM AUD_PIPELINES_RUN_LOG ORDER BY PIPELINE_RUN_ID")
                ).scalars().all() == ["SUCCESS", "SUCCESS"]
            with (
                open_warehouse(
                    project.config, LocalLocker(project.engine, project.config)
                ) as warehouse,
                warehouse.connect() as conn,
            ):
                assert conn.execute(text("SELECT COUNT(*) FROM proof")).scalar_one() == 1
        finally:
            (project.config.project_dir / "repaired").touch()
            (project.config.project_dir / "release").touch()


@pytest.mark.parametrize(
    "empty_engine_db",
    [pytest.param("postgresql", marks=pytest.mark.engine_postgres)],
    indirect=True,
)
def test_postgres_outage_fences_the_supervisor_and_recovers(cli_project, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    import psycopg

    from etl_craft.config import load_config
    from etl_craft.execution import leases
    from etl_craft.execution.pipeline import run_pipeline
    from fixtures.services import POSTGRES_PASSWORD, POSTGRES_USER, require

    project = cli_project
    install_writer(project, hold=True)
    monkeypatch.setattr(leases, "HEARTBEAT_SECONDS", 0.1)
    # The outage outlasts the lease, so the supervisor cannot renew through it and is fenced.
    monkeypatch.setattr(leases, "LEASE_SECONDS", 2)
    service = require("postgres")
    database = project.engine.url.database

    def execute():
        try:
            return run_pipeline(project.engine, load_config(project.config.config_path), "P")
        except Exception as error:
            return error

    with (
        psycopg.connect(
            host=service.host,
            port=service.port,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            dbname="postgres",
            autocommit=True,
        ) as admin,
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        future = pool.submit(contextvars.copy_context().run, execute)
        try:
            project.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected="RUNNING", timeout=30)
            admin.execute(
                psycopg.sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS false").format(
                    psycopg.sql.Identifier(database)
                )
            )
            terminated = admin.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname=%s",
                (database,),
            ).fetchall()
            assert terminated and all(row[0] for row in terminated)
            time.sleep(5)
        finally:
            admin.execute(
                psycopg.sql.SQL("ALTER DATABASE {} ALLOW_CONNECTIONS true").format(
                    psycopg.sql.Identifier(database)
                )
            )
            (project.config.project_dir / "release").touch()
        outcome = future.result(timeout=30)
        assert isinstance(outcome, Exception), outcome
    project.engine.dispose()
    with project.engine.begin() as conn:
        past = datetime.now(UTC) - timedelta(seconds=1)
        conn.execute(text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past"), {"past": past})
        conn.execute(
            text("UPDATE AUD_PIPELINES_RUN_LOG SET LEASE_EXPIRES_AT=:past"), {"past": past}
        )
    code, output = project.run("run", "--reason", "test requested run", "--pipeline-code", "P")
    assert code == 0, output
    assert_complete(project)
