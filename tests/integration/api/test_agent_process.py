"""Real agents execute project files through HTTP without Engine DB credentials."""

import json
import os
import signal
import threading
import time

import pytest
from sqlalchemy import text

from etl_craft.config import load_config
from etl_craft.core.actor import SYSTEM_ACTOR
from etl_craft.core.enums import ActionName, ApiRole
from etl_craft.engine.queries import statement
from etl_craft.services.operations import OperationContext
from etl_craft.services.operations.actions import invoke
from fixtures.cluster import publish_project

pytestmark = pytest.mark.parametrize(
    "empty_engine_db",
    [pytest.param("postgresql", marks=pytest.mark.engine_postgres)],
    indirect=True,
)


SCRIPT_OUTPUT = (
    "import logging, subprocess, sys, threading, warnings\n"
    "from etl_craft.scripting import ScriptResult\n"
    "logging.basicConfig(level=logging.INFO)\n"
    "def run(task):\n"
    "    print('project copy ran')\n"
    "    task.logger.info('marker task logger')\n"
    "    logging.getLogger('vendor.client').info('marker named logger')\n"
    "    logging.info('marker root logger')\n"
    "    sys.stderr.write('marker stderr\\n')\n"
    "    warnings.warn('marker warning')\n"
    "    subprocess.run(['sh', '-c', 'echo marker command out; echo marker command err >&2'],"
    " check=True)\n"
    "    worker = threading.Thread(target=lambda: task.logger.info('marker thread'))\n"
    "    worker.start(); worker.join()\n"
    "    return ScriptResult(7)\n"
)
"""A script writing every way a production script logs: each line must reach the task log."""


@pytest.mark.parametrize("script", ["plain", "fan-out", "output"])
def test_agent_runs_its_pinned_bundle_without_engine_or_store_credentials(
    cluster, monkeypatch, script
):
    p, url, token, agent_dir = cluster
    fan_out = script == "fan-out"
    if script == "output":
        (agent_dir / "python_scripts" / "load.py").write_text(SCRIPT_OUTPUT)
    if fan_out:
        (agent_dir / "python_scripts" / "load.py").write_text(
            "from etl_craft.scripting import ScriptResult\n"
            "def run(task):\n"
            "    print('project copy ran')\n"
            "    return task.fan_out(['first','second'], "
            "lambda key: ScriptResult(4 if key == 'first' else 3), max_items=2)\n"
        )
    publish_project(p, agent_dir)
    controller = p.start("controller", "--no-ui")
    code, output = p.run(
        "run",
        "--reason",
        "test requested run",
        "--pipeline-code",
        "P",
        "--init-only",
        "--run-key",
        "agent-test",
    )
    assert code == 0, output
    p.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected="QUEUED")
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    agent = p.start("agent", "--api", url, "--project-dir", str(agent_dir), "--drain-seconds", "0")
    try:
        p.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected="SUCCESS", timeout=20)
        with p.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT LEASE_OWNER_ID AS owner_id, ROWS_WRITTEN AS rows_written "
                    "FROM AUD_TASK_ATTEMPTS"
                )
            ).one()
            logs = conn.execute(
                text(
                    "SELECT CONTENT AS content FROM SYS_ATTEMPT_LOG_CHUNKS ORDER BY SEQUENCE_NUMBER"
                )
            ).all()
        if fan_out:
            with p.engine.connect() as conn:
                items = conn.execute(
                    text(
                        "SELECT ITEM_KEY AS key, ROW_COUNT AS rows FROM AUD_TASK_ITEMS "
                        "WHERE STATUS='SUCCESS' ORDER BY ITEM_KEY"
                    )
                ).all()
                assert [(r.key, r.rows) for r in items] == [("first", 4), ("second", 3)]
        assert row.owner_id == str(token.metadata.token_id)
        assert row.rows_written == 7
        code, output = p.run("agent", "health", "--project-dir", str(agent_dir))
        assert code == 0, output
        text_log = "".join(r.content for r in logs)
        assert "project copy ran" in text_log
        if script == "output":
            for marker in (
                "task logger",
                "named logger",
                "root logger",
                "stderr",
                "warning",
                "command out",
                "command err",
                "thread",
            ):
                assert f"marker {marker}" in text_log, marker
        # The agent's own line comes first, before the task process has imported anything.
        assert " INFO etl_craft.agent.loop: attempt " in logs[0].content.splitlines()[0]
        assert "claimed by agent" in logs[0].content and "starting the task process" in text_log
        order = [text_log.index(s) for s in ("loading project bundle", "loaded project bundle in")]
        assert order == sorted(order) and order[-1] < text_log.index("PYTHON handler, on host ")
        assert "task succeeded in " in text_log
        agent.signal(signal.SIGTERM)
        # Sooner than its next ten-second renewal, so a slot that frees now takes no new task.
        p.wait_for("SELECT STATUS FROM SYS_AGENTS", expected="DRAINING", timeout=3)
        assert agent.wait(timeout=40) == 0, agent.output
        p.wait_for("SELECT STATUS FROM SYS_AGENTS", expected="GONE")
    except AssertionError as error:
        raise AssertionError(
            f"{error}\nagent:\n{agent.output}\ncontroller:\n{controller.output}"
        ) from error


def test_a_one_slot_agent_starts_the_next_task_as_soon_as_its_slot_frees(cluster, monkeypatch):
    from datetime import timedelta

    from fixtures.metadata import add_task

    p, url, token, agent_dir = cluster
    with p.engine.begin() as conn:
        add_task(conn, p.pipeline_id, "next", "PYTHON", SCRIPT_FILE="python_scripts/load.py")
    publish_project(p, agent_dir)
    p.start("controller", "--no-ui")
    run = ("run", "--reason", "one slot", "--pipeline-code", "P", "--init-only", "--run-key", "one")
    code, output = p.run(*run)
    assert code == 0, output
    p.wait_for("SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS WHERE STATUS='QUEUED'", expected=2)
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    one_slot = ("--python-slots", "1", "--drain-seconds", "0")
    p.start("agent", "--api", url, "--project-dir", str(agent_dir), *one_slot)

    p.wait_for(
        "SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS WHERE STATUS='SUCCESS'", expected=2, timeout=60
    )
    with p.engine.connect() as conn:
        first, second = conn.execute(
            text(
                "SELECT CLAIMED_AT AS claimed, ENDED_AT AS ended FROM AUD_TASK_ATTEMPTS "
                "ORDER BY CLAIMED_AT"
            )
        ).all()
    # A claim poll lasts 30 seconds; the end of a task must answer the one already open.
    assert timedelta(0) <= second.claimed - first.ended < timedelta(seconds=10)


@pytest.fixture
def privacy_key(monkeypatch):
    """Set before ``cluster`` starts the API, which deletes erased rows for its agents."""
    monkeypatch.setenv("ERASURE_HMAC", "test-hmac-secret")


@pytest.mark.usefixtures("privacy_key")
@pytest.mark.parametrize("fails", [False, True])
def test_the_api_erases_what_an_agents_script_wrote_to_a_duckdb_file(cluster, monkeypatch, fails):
    import duckdb
    import yaml

    from fixtures.actions import act
    from fixtures.metadata import add_pipeline, add_task

    p, url, token, agent_dir = cluster
    for path in (p.config.config_path, agent_dir / "craft-connector.yml"):
        raw = yaml.safe_load(path.read_text()) | {"Privacy": {"Hmac_secret": "ERASURE_HMAC"}}
        path.write_text(yaml.safe_dump(raw, sort_keys=False))
    p.config = load_config(p.config.config_path)
    warehouse = p.config.warehouse.jdbc_url.removeprefix("jdbc:duckdb:")
    with duckdb.connect(warehouse) as conn:
        conn.execute("CREATE TABLE people (person VARCHAR, n INTEGER)")
    (agent_dir / "python_scripts" / "load.py").write_text(
        "from sqlalchemy import text\n"
        "from etl_craft.scripting import ScriptResult\n"
        "ROWS = \"('erased', 1), ('kept', 2)\"\n"
        "def run(task):\n"
        "    with task.warehouse() as engine, engine.begin() as conn:\n"
        "        conn.execute(text('INSERT INTO people VALUES ' + ROWS))\n"
        + ("    raise RuntimeError('source closed mid-load')\n" if fails else "")
        + "    return ScriptResult(2)\n"
    )
    with p.engine.begin() as conn:
        pipeline = add_pipeline(conn, "RESENDING")
        script = {"SCRIPT_FILE": "python_scripts/load.py", "TARGET_OBJECT": "main.people"}
        add_task(conn, pipeline, "land", "PYTHON", **script)
    publish_project(p, agent_dir)
    ctx = OperationContext(p.engine, p.config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    entry = {"table": "main.people", "column": "person", "value": "erased"}
    act(ctx, ActionName.ERASE, **entry, reason="request received")
    p.start("controller", "--no-ui")
    run = ("--pipeline-code", "RESENDING", "--init-only", "--run-key", "resend")
    code, output = p.run("run", "--reason", "an erased key is sent again", *run)
    assert code == 0, output
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    agent = p.start("agent", "--api", url, "--project-dir", str(agent_dir), "--drain-seconds", "0")

    ended = "SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS WHERE ENDED_AT IS NOT NULL"
    p.wait_for(ended, expected=1, timeout=30)
    with p.engine.connect() as conn:
        attempt = conn.execute(
            text(
                "SELECT STATUS AS status, ERROR_MESSAGE AS error, DELETE_COUNT AS deleted "
                "FROM AUD_TASK_ATTEMPTS"
            )
        ).one()
    if fails:
        assert attempt.status == "FAILED" and "source closed mid-load" in attempt.error
    else:
        assert (attempt.status, attempt.deleted) == ("SUCCESS", 1), (attempt.error, agent.output)
    with duckdb.connect(warehouse) as conn:
        assert conn.execute("SELECT person FROM people").fetchall() == [("kept",)]


@pytest.mark.parametrize("fan_out", [False, True], ids=["one-batch", "fan-out"])
def test_an_agents_script_lands_rows_and_sets_rejects_aside(cluster, monkeypatch, fan_out):
    import duckdb

    from fixtures.metadata import add_pipeline, add_source_column, add_task, set_task_target

    p, url, token, agent_dir = cluster
    warehouse = p.config.warehouse.jdbc_url.removeprefix("jdbc:duckdb:")
    columns = {
        "id": "BIGINT",
        "ec_pipeline_id": "BIGINT",
        "ec_pipeline_run_id": "BIGINT",
        "ec_task_run_id": "BIGINT",
        "ec_row_id": "BIGINT",
        "ec_created_at": "TIMESTAMP WITH TIME ZONE",
        "ec_landing_task_id": "BIGINT",
        "ec_item_key": "VARCHAR",
    }
    with duckdb.connect(warehouse) as conn:
        declared = ", ".join(f"{name} {kind}" for name, kind in columns.items())
        conn.execute(f"CREATE TABLE people ({declared})")
    land = "ScriptResult(task.replace_landing(iter([{{'id': '1'}}, {{'id': 'x'}}]){key}))"
    body = (
        "task.fan_out(['only'], lambda key: " + land.format(key=", item_key=key") + ", max_items=1)"
        if fan_out
        else land.format(key="")
    )
    (agent_dir / "python_scripts" / "load.py").write_text(
        f"from etl_craft.scripting import ScriptResult\ndef run(task):\n    return {body}\n"
    )
    with p.engine.begin() as conn:
        pipeline = add_pipeline(conn, "LANDING")
        script = {"SCRIPT_FILE": "python_scripts/load.py", "SCRIPT_KIND": "INGESTION"}
        task = add_task(conn, pipeline, "land", "PYTHON", **script)
        for position, (name, kind) in enumerate(columns.items(), 1):
            add_source_column(conn, "main.people", name, kind, position)
        set_task_target(conn, task, "main.people")
        conn.execute(
            text(
                "INSERT INTO CFG_LOAD_RULES (PIPELINE_ID, TASK_ID, COLUMN_NAME, PROBLEM, "
                "ACTION, ROW_LIMIT, ACTIVE_FLAG) "
                "VALUES (:pipeline, :task, 'id', 'BAD_NUMBER', 'REJECT', '1', 'Y')"
            ),
            {"pipeline": pipeline, "task": task},
        )
    publish_project(p, agent_dir)
    p.start("controller", "--no-ui")
    run = ("--pipeline-code", "LANDING", "--init-only", "--run-key", "land")
    code, output = p.run("run", "--reason", "rows land on an agent", *run)
    assert code == 0, output
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    agent = p.start("agent", "--api", url, "--project-dir", str(agent_dir), "--drain-seconds", "0")

    ended = "SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS WHERE ENDED_AT IS NOT NULL"
    p.wait_for(ended, expected=1, timeout=30)
    with p.engine.connect() as conn:
        attempt = conn.execute(
            text("SELECT STATUS AS status, ERROR_MESSAGE AS error FROM AUD_TASK_ATTEMPTS")
        ).one()
    assert attempt.status == "SUCCESS", (attempt.error, agent.output)
    with duckdb.connect(warehouse) as conn:
        assert conn.execute("SELECT id FROM people").fetchall() == [(1,)]
        assert conn.execute("SELECT id, ec_reject_column FROM people__rejects").fetchall() == [
            ("x", "id")
        ]


@pytest.mark.chaos
@pytest.mark.parametrize("failure", ["agent-killed", "api-cut-off"])
def test_a_lost_agent_stops_its_writer_before_a_second_holder(cluster, monkeypatch, failure):
    from datetime import UTC, datetime, timedelta

    from etl_craft.core.actor import acting_as
    from etl_craft.execution.reconcile import reconcile
    from etl_craft.handlers.resources import LocalLocker
    from etl_craft.warehouse.connection import open_warehouse
    from fixtures.races import watch_process_exit

    p, url, token, agent_dir = cluster
    (agent_dir / "python_scripts" / "load.py").write_text(
        "import threading\n"
        "from sqlalchemy import text\n"
        "def run(task):\n"
        "    with task.warehouse() as engine:\n"
        "        with engine.begin() as conn:\n"
        '            conn.execute(text("CREATE TABLE evidence (id INTEGER)"))\n'
        f'        __import__("pathlib").Path({str(agent_dir / "writing")!r}).touch()\n'
        "        counter = 0\n"
        "        while True:\n"
        "            with engine.begin() as conn:\n"
        '                conn.execute(text("INSERT INTO evidence VALUES (:id)"), {"id": counter})\n'
        "            counter += 1\n"
        "            threading.Event().wait(.02)\n"
    )
    publish_project(p, agent_dir)
    p.start("controller", "--no-ui")
    code, output = p.run(
        "run",
        "--reason",
        "test requested run",
        "--pipeline-code",
        "P",
        "--init-only",
        "--run-key",
        failure,
    )
    assert code == 0, output
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    agent = p.start("agent", "--api", url, "--project-dir", str(agent_dir), "--drain-seconds", "0")
    deadline = time.monotonic() + 20
    while not (agent_dir / "writing").exists():
        assert time.monotonic() < deadline, agent.output
        assert agent.process.poll() is None, agent.output
        threading.Event().wait(0.02)
    with p.engine.connect() as conn:
        attempt = conn.execute(
            text(
                "SELECT ATTEMPT_ID AS attempt_id, PROCESS_ID AS pid, PROCESS_BIRTH AS birth, "
                "LEASE_EXPIRES_AT AS lease FROM AUD_TASK_ATTEMPTS"
            )
        ).one()
    with watch_process_exit(attempt.pid, attempt.birth) as exited:
        if failure == "agent-killed":
            agent.signal(signal.SIGKILL)
            agent.wait()
        else:
            ui = next(command for command in p.processes if "ui" in command.process.args)
            ui.signal(signal.SIGKILL)
            ui.wait()
        assert exited(5 if failure == "agent-killed" else 55), (
            f"writer pid={attempt.pid} did not exit after {failure}: {agent.output}"
        )
    # The old writer must end while its reservation still excludes a successor.
    assert datetime.now(UTC) < attempt.lease
    with p.engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past WHERE ATTEMPT_ID=:id"),
            {"past": datetime.now(UTC) - timedelta(seconds=1), "id": attempt.attempt_id},
        )
    with acting_as(SYSTEM_ACTOR):
        reconcile(p.engine)
        config = load_config(agent_dir / "craft-connector.yml", agent=True)
        with (
            open_warehouse(config, LocalLocker(p.engine, p.config)) as warehouse,
            warehouse.begin() as conn,
        ):
            before = conn.execute(text("SELECT COUNT(*) AS n FROM evidence")).scalar_one()
            conn.execute(text("INSERT INTO evidence VALUES (-1)"))
            assert (
                conn.execute(text("SELECT COUNT(*) AS n FROM evidence")).scalar_one() == before + 1
            )
    with p.engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT STATUS AS status FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
                {"id": attempt.attempt_id},
            ).scalar_one()
            == "LOST"
        )


@pytest.mark.parametrize("lost_notification", [False, True])
def test_agent_cancel_is_acknowledged_by_notification_or_renewal(
    cluster, monkeypatch, lost_notification
):
    from etl_craft.core.enums import ControlAction
    from etl_craft.engine import resource_locks
    from etl_craft.services.operations.requests import ControlRequest
    from fixtures.cancellation import wait_for

    p, url, token, agent_dir = cluster
    (agent_dir / "python_scripts" / "load.py").write_text(
        "import threading\n"
        "def run(task):\n"
        f"    __import__('pathlib').Path({str(agent_dir / 'ready')!r}).touch()\n"
        "    threading.Event().wait(120)\n",
        encoding="utf-8",
    )
    publish_project(p, agent_dir)
    controller = p.start("controller", "--no-ui")
    code, output = p.run(
        "run",
        "--reason",
        "test requested run",
        "--pipeline-code",
        "P",
        "--init-only",
        "--run-key",
        "cancel",
    )
    assert code == 0, output
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    agent = p.start("agent", "--api", url, "--project-dir", str(agent_dir), "--drain-seconds", "0")
    wait_for(lambda: (agent_dir / "ready").exists())
    if lost_notification:
        monkeypatch.setattr(resource_locks, "notify", lambda *args: None)
    ctx = OperationContext(p.engine, p.config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    started = time.monotonic()
    pending = invoke(
        ctx,
        ActionName.CONTROL,
        ControlRequest(
            pipeline_code="P", action=ControlAction.ABORT, reason="cancel an agent attempt"
        ),
    )
    try:
        p.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected="CANCELLED", timeout=15)
        p.wait_for(
            "SELECT STATUS FROM AUD_CONTROL_REQUESTS WHERE CONTROL_ID=" + str(pending.control_id),
            expected="COMPLETED",
            timeout=5,
        )
        assert time.monotonic() - started < (14 if lost_notification else 6)
        with p.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT CANCEL_REQUESTED_AT AS requested, "
                    "CANCEL_ACKNOWLEDGED_AT AS acknowledged "
                    "FROM AUD_TASK_ATTEMPTS"
                )
            ).one()
        assert row.requested is not None and row.acknowledged is not None
    except AssertionError as error:
        raise AssertionError(
            f"{error}\nagent:\n{agent.output}\ncontroller:\n{controller.output}"
        ) from error


def test_api_publication_needs_only_project_files_and_a_person_token(cluster, monkeypatch):
    from fixtures.engine_db import SECRET_VAR

    project, url, _, _ = cluster
    with monkeypatch.context() as isolated:
        isolated.delenv(SECRET_VAR)
        code, output = project.run("deploy", "--api", url, "--format", "json")
    assert code == 0, output
    with project.engine.connect() as conn:
        bundle = conn.execute(
            text("SELECT BUNDLE_ID AS bundle_id FROM AUD_PROJECT_BUNDLES WHERE BUNDLE_ID=:id"),
            {"id": json.loads(output)["bundle_id"]},
        ).scalar_one()
    assert bundle in output


@pytest.mark.chaos
def test_agent_killed_after_upload_leaves_chunks_for_a_restarted_controller(cluster, monkeypatch):
    import os
    from datetime import UTC, datetime, timedelta

    from etl_craft.core.actor import acting_as
    from etl_craft.execution.reconcile import reconcile
    from etl_craft.services.operations.requests import LogInput

    p, url, token, agent_dir = cluster
    controller_token = os.environ["ETL_CRAFT_TOKEN"]
    publish_project(p, agent_dir)
    controller = p.start("controller", "--no-ui")
    code, output = p.run(
        "run",
        "--reason",
        "test requested run",
        "--pipeline-code",
        "P",
        "--init-only",
        "--run-key",
        "log-loss",
    )
    assert code == 0, output
    p.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected="QUEUED")
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    agent = p.start(
        "agent", "--api", url, "--project-dir", str(agent_dir), fault="agent.after_log_upload:kill"
    )
    assert agent.wait(timeout=20) == 137, agent.output
    controller.signal(signal.SIGKILL)
    assert controller.wait(timeout=20) == -signal.SIGKILL, controller.output
    with acting_as(SYSTEM_ACTOR), p.engine.begin() as conn:
        before = conn.execute(
            text("SELECT CONTENT AS content FROM SYS_ATTEMPT_LOG_CHUNKS ORDER BY SEQUENCE_NUMBER")
        ).all()
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past"),
            {"past": datetime.now(UTC) - timedelta(seconds=1)},
        )
    assert before
    reconcile(p.engine)
    monkeypatch.setenv("ETL_CRAFT_TOKEN", controller_token)
    restarted = p.start("controller", "--no-ui")
    p.wait_for(
        "SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS WHERE LOG_PATH IS NOT NULL", expected=1, timeout=20
    )
    with p.engine.connect() as conn:
        row = conn.execute(
            text("SELECT ATTEMPT_ID AS attempt_id, STATUS AS status FROM AUD_TASK_ATTEMPTS")
        ).one()
    assert row.status == "LOST"
    ctx = OperationContext(p.engine, p.config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    assert (
        b"".join(invoke(ctx, ActionName.LOGS, LogInput(attempt_id=row.attempt_id)))
        == "".join(r.content for r in before).encode()
    )
    restarted.signal(signal.SIGTERM)
    assert restarted.wait(timeout=20) == 0, restarted.output


def test_a_controller_restart_leaves_the_agents_tasks_running(cluster, monkeypatch):
    import os

    from fixtures.cancellation import wait_for

    p, url, token, agent_dir = cluster
    controller_token = os.environ["ETL_CRAFT_TOKEN"]
    (agent_dir / "python_scripts" / "load.py").write_text(
        "import pathlib, time\n"
        "from etl_craft.scripting import ScriptResult\n"
        "def run(task):\n"
        f"    pathlib.Path({str(agent_dir / 'ready')!r}).touch()\n"
        f"    while not pathlib.Path({str(agent_dir / 'release')!r}).exists():\n"
        "        time.sleep(0.05)\n"
        "    return ScriptResult(1)\n",
        encoding="utf-8",
    )
    publish_project(p, agent_dir)
    controller = p.start("controller", "--no-ui")
    code, output = p.run("run", "--reason", "held", "--pipeline-code", "P", "--init-only")
    assert code == 0, output
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    agent = p.start("agent", "--api", url, "--project-dir", str(agent_dir), "--drain-seconds", "0")
    try:
        wait_for((agent_dir / "ready").exists)
        controller.signal(signal.SIGTERM)
        assert controller.wait(timeout=20) == 0, controller.output
        with p.engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT STATUS AS status, CANCEL_REQUESTED_AT AS requested "
                    "FROM AUD_TASK_ATTEMPTS"
                )
            ).one()
        assert (row.status, row.requested) == ("RUNNING", None)
        monkeypatch.setenv("ETL_CRAFT_TOKEN", controller_token)
        controller = p.start("controller", "--no-ui")
        (agent_dir / "release").touch()
        p.wait_for("SELECT STATUS FROM AUD_PIPELINE_RUNS", expected="SUCCESS", timeout=30)
        p.wait_for("SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS", expected=1)
    except AssertionError as error:
        raise AssertionError(
            f"{error}\nagent:\n{agent.output}\ncontroller:\n{controller.output}"
        ) from error


def test_a_start_the_engine_db_answers_slowly_still_runs_the_task_once(cluster, monkeypatch):
    p, url, token, agent_dir = cluster
    publish_project(p, agent_dir)
    controller = p.start("controller", "--no-ui")
    code, output = p.run("run", "--reason", "slow", "--pipeline-code", "P", "--init-only")
    assert code == 0, output
    p.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected="QUEUED")
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    with p.engine.connect() as holder:
        # A start takes this lock, so it can answer only once the test lets go of it.
        holder.execute(statement(holder, "window_lock"))
        agent = p.start(
            "agent", "--api", url, "--project-dir", str(agent_dir), "--drain-seconds", "0"
        )
        p.wait_for(
            "SELECT MAX(clock_timestamp() - query_start) > interval '7 seconds' "
            "FROM pg_stat_activity WHERE datname = current_database() "
            "AND wait_event_type = 'Lock' AND query LIKE '%pg_advisory_xact_lock%'",
            expected=True,
            timeout=40,
        )
    try:
        p.wait_for("SELECT STATUS FROM AUD_PIPELINE_RUNS", expected="SUCCESS", timeout=30)
        p.wait_for("SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS", expected=1)
    except AssertionError as error:
        raise AssertionError(
            f"{error}\nagent:\n{agent.output}\ncontroller:\n{controller.output}"
        ) from error


def test_children_never_receive_agent_token(cluster, monkeypatch):
    import os

    import yaml

    from fixtures.cluster import start_ui

    p, url, token, agent_dir = cluster
    bootstrap = agent_dir / "craft-connector.yml"
    raw = yaml.safe_load(bootstrap.read_text())
    raw["Secrets"]["Profile"] = "ETL_CRAFT_AUTH"
    monkeypatch.setenv("ETL_CRAFT_AUTH", "dev")
    raw["Orchestration"]["Email"] = {
        "Host": "localhost",
        "Port": 1025,
        "From_address": "demo@example.test",
        "Auth_mode": "PASSWORD",
        "User": "demo",
        "Secret": "PINNED_EMAIL_PASSWORD",
    }
    raw["Privacy"] = {"Hmac_secret": "PINNED_PRIVACY_SECRET"}
    bootstrap.write_text(yaml.safe_dump(raw, sort_keys=False))
    monkeypatch.setenv("PINNED_PRIVACY_SECRET", "pinned-host-only")
    monkeypatch.setenv("CURRENT_PRIVACY_SECRET", "current-host-only")
    monkeypatch.setenv("PINNED_EMAIL_PASSWORD", "pinned-example-only")
    monkeypatch.setenv("CURRENT_EMAIL_PASSWORD", "current-example-only")
    _, url = start_ui(p)
    (agent_dir / "python_scripts" / "load.py").write_text(
        "import os, sys, json\n"
        "from pathlib import Path\n"
        "from urllib.request import Request, urlopen\n"
        "from urllib.error import HTTPError\n"
        "from etl_craft import __version__\n"
        "from etl_craft.scripting import ScriptResult\n"
        "def run(task):\n"
        "    assert 'ETL_CRAFT_TOKEN' not in os.environ\n"
        "    assert 'PINNED_PRIVACY_SECRET' not in os.environ\n"
        "    assert 'CURRENT_PRIVACY_SECRET' not in os.environ\n"
        "    assert 'ETL_CRAFT_REFRESH_TOKEN' not in os.environ\n"
        "    assert not any(name.startswith('ETL_CRAFT_') for name in os.environ)\n"
        "    assert os.environ['MONGO_PASSWORD'] == 'test-agent-source'\n"
        f"    assert {p.config.engine.secret_var!r} not in os.environ\n"
        "    assert os.environ['PINNED_EMAIL_PASSWORD'] == 'pinned-example-only'\n"
        "    work = json.loads(Path(sys.argv[sys.argv.index('--work-file')+1]).read_text())\n"
        "    attempt = work['task']['attempt_id']\n"
        "    api = sys.argv[sys.argv.index('--api')+1]\n"
        "    request = Request(api+'/api/v1/agent/log', method='POST',\n"
        "        headers={'Authorization':'Bearer '+work['credential'], 'C"
        "ontent-Type':'application/json'},\n"
        "        data=json.dumps({'version':__version__,'attempt_id':attem"
        "pt+1,'sequence':0,'content':'foreign'}).encode())\n"
        "    try:\n"
        "        urlopen(request, timeout=5)\n"
        "    except HTTPError as error:\n"
        "        assert error.code == 403\n"
        "    else:\n"
        "        raise AssertionError('foreign attempt accepted')\n"
        "    print('attempt boundary checked')\n"
        "    return ScriptResult(7)\n"
    )
    publish_project(p, agent_dir)
    raw["Orchestration"]["Email"]["Secret"] = "CURRENT_EMAIL_PASSWORD"
    raw["Privacy"]["Hmac_secret"] = "CURRENT_PRIVACY_SECRET"
    bootstrap.write_text(yaml.safe_dump(raw, sort_keys=False))
    controller = p.start("controller", "--no-ui")
    code, output = p.run(
        "run",
        "--reason",
        "test requested run",
        "--pipeline-code",
        "P",
        "--init-only",
        "--run-key",
        "credential-test",
    )
    assert code == 0, output
    p.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected="QUEUED")
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    monkeypatch.setenv("ETL_CRAFT_REFRESH_TOKEN", "must-not-reach-the-task")
    monkeypatch.setenv("MONGO_PASSWORD", "test-agent-source")
    for name in ("PINNED_PRIVACY_SECRET", "CURRENT_PRIVACY_SECRET", p.config.engine.secret_var):
        if name and name in os.environ:
            monkeypatch.delenv(name)
    agent = p.start("agent", "--api", url, "--project-dir", str(agent_dir), "--drain-seconds", "0")
    try:
        p.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected="SUCCESS", timeout=25)
    except AssertionError as error:
        with p.engine.connect() as conn:
            messages = conn.execute(
                text("SELECT ERROR_MESSAGE AS message FROM AUD_TASK_RUNS")
            ).all()
            chunks = conn.execute(
                text("SELECT CONTENT AS content FROM SYS_ATTEMPT_LOG_CHUNKS")
            ).all()
        raise AssertionError(
            f"{error}\n{messages}\n{chunks}\n{agent.output}\n{controller.output}"
        ) from error
    finally:
        agent.signal(signal.SIGTERM)
        agent.wait(timeout=40)


def test_api_only_agent_runs_upload_validation_and_load(cluster, monkeypatch):
    from etl_craft.core.actor import Actor, acting_as
    from etl_craft.core.enums import ActorKind
    from etl_craft.services.operations.uploads import UploadRequest, receive
    from fixtures.metadata import add_dependency, add_task

    p, url, token, agent_dir = cluster
    (agent_dir / "validation_scripts").mkdir()
    (agent_dir / "validation_scripts/check.py").write_text(
        "def validate(task):\n"
        "    rows = list(task.reader.rows())\n"
        "    assert rows == [('id', 'name'), ('1', 'accepted')]\n"
    )
    (agent_dir / "python_scripts/load.py").write_text(
        "from sqlalchemy import text\n"
        "from etl_craft.scripting import ScriptResult\n"
        "def run(task):\n"
        "    with task.warehouse() as engine, engine.begin() as conn:\n"
        "        conn.execute(text('CREATE TABLE uploaded "
        "(id INTEGER,UPLOAD_ID BIGINT,EC_CREATED_BY VARCHAR,EC_UPDATED_BY VARCHAR)'))\n"
        "        for upload in task.uploads:\n"
        "            assert upload.path.read_bytes() == b'id|name\\n1|accepted\\n'\n"
        "            conn.execute(text('INSERT INTO uploaded VALUES "
        "(1,:id,:account,:account)'), {'id': upload.upload_id,'account': upload.account})\n"
        "    return ScriptResult(1)\n"
    )
    ctx = OperationContext(p.engine, p.config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    from fixtures.actions import act

    act(ctx, ActionName.ACCOUNT_ADD, name="steward", role=ApiRole.ADMIN, oidc_subject="steward")
    with p.engine.begin() as conn:
        pipeline = conn.execute(text("SELECT PIPELINE_ID AS id FROM CFG_PIPELINES")).scalar_one()
        load = conn.execute(text("SELECT TASK_ID AS id FROM CFG_TASKS")).scalar_one()
        validation = add_task(
            conn,
            pipeline,
            "check",
            "FILE_VALIDATION",
            SCRIPT_FILE="validation_scripts/check.py",
            FILE_FORMAT="CSV",
        )
        add_dependency(conn, pipeline, load, validation, "HAS_DATA")
        conn.execute(text("UPDATE CFG_PIPELINES SET STEWARDABLE_FLAG='Y'"))
    publish_project(p, agent_dir)
    ctx = OperationContext(
        p.engine,
        p.config,
        Actor("steward", ActorKind.USER),
        role=ApiRole.ADMIN,
        project="default",
        project_id=1,
    )
    with receive(ctx, UploadRequest(pipeline_code="P")) as receipt:
        receipt.begin_file("data.csv", "text/csv")
        receipt.write(b"id|name\n1|accepted\n")
    controller = p.start("controller", "--no-ui")
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    agent = p.start("agent", "--api", url, "--project-dir", str(agent_dir), "--drain-seconds", "0")
    try:
        p.wait_for("SELECT STATUS FROM AUD_PIPELINE_RUNS", expected="SUCCESS", timeout=40)
        with acting_as(SYSTEM_ACTOR), p.engine.connect() as conn:
            row = conn.execute(
                text("SELECT STATUS AS status,UPLOADED_BY AS account FROM AUD_UPLOADS")
            ).one()
        assert row.status == "LOADED" and row.account == "steward"
        from etl_craft.warehouse.connection import open_warehouse

        with open_warehouse(p.config) as warehouse, warehouse.connect() as conn:
            row = conn.execute(
                text("SELECT EC_CREATED_BY AS creator,EC_UPDATED_BY AS writer FROM uploaded")
            ).one()
        assert row.creator == row.writer == "steward"
    except AssertionError as error:
        with p.engine.connect() as conn:
            failures = (
                conn.execute(text("SELECT ERROR_MESSAGE AS error FROM AUD_TASK_ATTEMPTS"))
                .scalars()
                .all()
            )
            logs = (
                conn.execute(text("SELECT CONTENT AS content FROM SYS_ATTEMPT_LOG_CHUNKS"))
                .scalars()
                .all()
            )
        raise AssertionError(
            f"{error}\nfailures:{failures}\nlogs:{logs}\nagent:\n{agent.output}"
            f"\ncontroller:\n{controller.output}"
        ) from error
    finally:
        agent.signal(signal.SIGTERM)
        agent.wait(timeout=40)


@pytest.mark.parametrize("killed", [False, True], ids=["empty", "sigkill"])
def test_explicit_small_python_agent_records_success_or_memory_failure(
    cluster, monkeypatch, killed
):
    from etl_craft.core.enums import AttemptStatus, FailureClass
    from etl_craft.core.resources import MIB, discover

    p, url, token, folder = cluster
    memory_mb = 1024 if killed else 256
    physical_mb = (discover().memory.value or 0) / MIB
    body = (
        "    import os, signal\n    os.kill(os.getpid(), signal.SIGKILL)\n"
        if killed
        else "    return ScriptResult(0)\n"
    )
    (folder / "python_scripts" / "load.py").write_text(
        "from etl_craft.scripting import ScriptResult\ndef run(task):\n" + body
    )
    with p.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO CFG_TASK_PARAMETERS (TASK_ID,PARAMETER_NAME,PARAMETER_VALUE) "
                "VALUES (:task,'MEMORY_REQUEST_MB',:memory)"
            ),
            {"task": p.task_id, "memory": "128"},
        )
    publish_project(p, folder)
    p.start("controller", "--no-ui")
    assert (
        p.run(
            "run",
            "--reason",
            "test requested run",
            "--pipeline-code",
            "P",
            "--init-only",
            "--run-key",
            "small-agent",
        )[0]
        == 0
    )
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    agent = p.start(
        "agent",
        "--api",
        url,
        "--project-dir",
        str(folder),
        "--cpu",
        "2",
        "--memory-mb",
        str(memory_mb),
        "--python-slots",
        "1",
        "--warehouse-slots",
        "0",
        "--drain-seconds",
        "0",
    )
    try:
        status = AttemptStatus.FAILED if killed else AttemptStatus.SUCCESS
        p.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected=status, timeout=30)
        assert "set explicitly to 1" in agent.output
        assert f"estimate allowed {int(killed)}" in agent.output
        if killed:
            with p.engine.connect() as conn:
                row = conn.execute(
                    text(
                        "SELECT ERROR_MESSAGE AS message, FAILURE_CLASS AS failure "
                        "FROM AUD_TASK_ATTEMPTS"
                    )
                ).one()
                logs = conn.execute(
                    text("SELECT CONTENT AS content FROM SYS_ATTEMPT_LOG_CHUNKS")
                ).all()
                host = conn.execute(text("SELECT HOST AS host FROM SYS_AGENTS")).scalar_one()
            assert row.failure == FailureClass.PERMANENT
            for part in (
                host,
                "SIGKILL",
                f"container memory limit {physical_mb:.0f} MB",
                "--python-slots=1",
                "lower",
                "explicitly recovering",
            ):
                assert part in row.message
                assert part in "".join(chunk.content for chunk in logs)
        agent.signal(signal.SIGTERM)
        assert agent.wait(timeout=30) == 0, agent.output
    except AssertionError as error:
        raise AssertionError(f"{error}\nagent:\n{agent.output}") from error


@pytest.mark.chaos
@pytest.mark.parametrize("outcome", ["FAILED", "TIMED_OUT"])
def test_agent_terminal_exit_records_real_evidence(cluster, monkeypatch, outcome):
    p, url, token, agent_dir = cluster
    script = (
        "from etl_craft.scripting import PermanentError\n"
        "def run(task):\n    raise PermanentError('deliberate failed writer')\n"
        if outcome == "FAILED"
        else "import threading\ndef run(task):\n    threading.Event().wait(120)\n"
    )
    (agent_dir / "python_scripts/load.py").write_text(script)
    with p.engine.begin() as conn:
        for name, value in (
            ("RETRY_ON", "NONE"),
            ("TASK_TIMEOUT_SECONDS", "3" if outcome == "TIMED_OUT" else "30"),
        ):
            conn.execute(
                text(
                    "INSERT INTO CFG_TASK_PARAMETERS (TASK_ID,PARAMETER_NAME,PARAMETER_VALUE) "
                    "VALUES (:task,:name,:value)"
                ),
                {"task": p.task_id, "name": name, "value": value},
            )
    publish_project(p, agent_dir)
    controller = p.start("controller", "--no-ui")
    code, output = p.run(
        "run",
        "--reason",
        "test requested run",
        "--pipeline-code",
        "P",
        "--init-only",
        "--run-key",
        "ending-evidence",
    )
    assert code == 0, output
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    agent = p.start("agent", "--api", url, "--project-dir", str(agent_dir), "--drain-seconds", "0")
    p.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected=outcome, timeout=30)
    p.wait_for("SELECT count(*) FROM AUD_ATTEMPT_END_CHECKS", expected=2, timeout=10)
    with p.engine.connect() as conn:
        evidence = (
            conn.execute(
                text(
                    "SELECT CHECKED_PART AS kind,CONFIRMATION_TYPE AS evidence_kind FROM "
                    "AUD_ATTEMPT_END_CHECKS"
                )
            )
            .mappings()
            .all()
        )
        attempt = conn.execute(
            text(
                "SELECT PROCESS_ID AS pid, PROCESS_BIRTH AS birth, AGENT_INSTANCE_ID AS instance "
                "FROM AUD_TASK_ATTEMPTS"
            )
        ).one()
        registered = conn.execute(
            text("SELECT INSTANCE_ID AS instance FROM SYS_AGENTS")
        ).scalar_one()
    assert {r["kind"] for r in evidence} == {"PROCESS", "QUERIES"}
    assert all(r["evidence_kind"] == "VERIFIED" for r in evidence)
    if outcome == "FAILED":
        with p.engine.connect() as conn:
            log = "".join(
                conn.execute(
                    text(
                        "SELECT CONTENT AS content FROM SYS_ATTEMPT_LOG_CHUNKS "
                        "ORDER BY SEQUENCE_NUMBER"
                    )
                ).scalars()
            )
        assert "ERROR etl_craft.agent.child: agent task failed" in log, log
        assert "PermanentError: deliberate failed writer" in log, log
    assert attempt.pid and attempt.birth and attempt.instance == registered
    agent.signal(signal.SIGTERM)
    assert agent.wait(timeout=40) == 0, agent.output + controller.output


@pytest.mark.chaos
def test_agent_start_transport_outage_retries_and_finishes_run(cluster, monkeypatch, tmp_path):
    import socket

    p, url, token, agent_dir = cluster
    with p.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO CFG_TASK_PARAMETERS (TASK_ID,PARAMETER_NAME,PARAMETER_VALUE) "
                "VALUES (:id, :name, :value)"
            ),
            [
                {"id": p.task_id, "name": "RETRIES", "value": "1"},
                {"id": p.task_id, "name": "RETRY_ON", "value": "TRANSIENT"},
                {"id": p.task_id, "name": "RETRY_DELAY_SECONDS", "value": "0"},
            ],
        )
    publish_project(p, agent_dir)
    controller = p.start("controller", "--no-ui")
    try:
        code, output = p.run(
            "run",
            "--pipeline-code",
            "P",
            "--init-only",
            "--run-key",
            "start-transport-outage",
            "--reason",
            "test interrupted agent START exchange",
        )
        assert code == 0, output
        p.wait_for("SELECT STATUS FROM AUD_TASK_ATTEMPTS", expected="QUEUED")
        with socket.socket() as unavailable:
            unavailable.bind(("127.0.0.1", 0))
            unavailable.listen()
            port = unavailable.getsockname()[1]
            (tmp_path / "sitecustomize.py").write_text(
                "import json, os\n"
                "from pathlib import Path\n"
                "from urllib.request import Request\n"
                "from etl_craft.agent import client\n"
                "original = client.open_request\n"
                "failed = False\n"
                "def open_request(request, timeout):\n"
                "    global failed\n"
                "    if not failed and request.full_url.endswith('/agent/report'):\n"
                "        data = json.loads(request.data)\n"
                "        if data.get('operation') == 'START' and data.get('pid') != os.getpid():\n"
                "            failed = True\n"
                f"            request = Request('http://127.0.0.1:{port}', method='POST')\n"
                "            try:\n"
                "                return original(request, 9)\n"
                "            except TimeoutError:\n"
                "                flags = os.WEXITED | os.WNOHANG | os.WNOWAIT\n"
                "                child = os.waitid(os.P_PID, data['pid'], flags)\n"
                f"                Path({str(tmp_path / 'child-exit')!r}).write_text(\n"
                "                    str(None if child is None else child.si_status))\n"
                "                raise\n"
                "    return original(request, timeout)\n"
                "client.open_request = open_request\n"
            )
            monkeypatch.setenv("PYTHONPATH", str(tmp_path))
            monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
            agent = p.start(
                "agent", "--api", url, "--project-dir", str(agent_dir), "--drain-seconds", "0"
            )
            try:
                try:
                    p.wait_for(
                        "SELECT STATUS FROM AUD_PIPELINE_RUNS", expected="SUCCESS", timeout=45
                    )
                except AssertionError as error:
                    with p.engine.connect() as conn:
                        evidence = (
                            conn.execute(
                                text(
                                    "SELECT ATTEMPT_ID AS id, STATUS AS status, PROCESS_ID AS pid, "
                                    "RETRY_NOT_BEFORE AS due, RETRY_ON AS retry_on, "
                                    "(RETRYABLE_FLAG='Y') AS retryable, "
                                    "FAILURE_CLASS AS failure_class, ERROR_MESSAGE AS message "
                                    "FROM AUD_TASK_ATTEMPTS ORDER BY ATTEMPT_NUMBER"
                                )
                            )
                            .mappings()
                            .all()
                        )
                    raise AssertionError(
                        f"{error}\nattempts={evidence}\nagent:\n{agent.output}\n"
                        f"controller:\n{controller.output}"
                    ) from error
                assert agent.process.poll() is None
                assert (tmp_path / "child-exit").read_text() == "None"
                with p.engine.connect() as conn:
                    rows = conn.execute(
                        text(
                            "SELECT STATUS AS status, (RETRYABLE_FLAG='Y') AS retryable, "
                            "FAILURE_CLASS AS failure_class, ERROR_MESSAGE AS message "
                            "FROM AUD_TASK_ATTEMPTS ORDER BY ATTEMPT_NUMBER"
                        )
                    ).all()
                    logs = conn.execute(
                        text(
                            "SELECT a.ATTEMPT_NUMBER AS number, c.CONTENT AS content "
                            "FROM SYS_ATTEMPT_LOG_CHUNKS c JOIN AUD_TASK_ATTEMPTS a "
                            "ON a.ATTEMPT_ID = c.ATTEMPT_ID ORDER BY c.SEQUENCE_NUMBER"
                        )
                    ).all()
                failed, retried = rows
                assert failed.status == "FAILED"
                assert failed.retryable and failed.failure_class == "TRANSIENT"
                assert "START report failed" in failed.message and "TimeoutError" in failed.message
                assert retried.status == "SUCCESS"
                first_log = "".join(row.content for row in logs if row.number == 1)
                assert "project copy ran" not in first_log
                assert (
                    "".join(row.content for row in logs if row.number == 2).count(
                        "project copy ran"
                    )
                    == 1
                )
            finally:
                agent.close()
    finally:
        controller.close()


FAILING_TRIGGER_STARTS = """
import json, os, signal
from pathlib import Path
from urllib.error import URLError
from etl_craft.agent import client
original, sent = client.open_request, Path({sent!r})
def open_request(request, timeout):
    report = json.loads(request.data) if request.full_url.endswith('/agent/report') else {{}}
    if report.get('operation') != 'START' or report.get('pid') != os.getpid():
        return original(request, timeout)
    number = len(list(sent.iterdir()))
    (sent / str(number)).touch()
    if number == 0:
        original(request, timeout)
        raise TimeoutError('timed out')
    if number == 1:
        os.kill(os.getpid(), signal.SIGKILL)
    if number == 3:
        raise URLError('refused')
    return original(request, timeout)
client.open_request = open_request
"""
"""A trigger's process reports its own start: these get no answer, no sender and no connection."""


@pytest.mark.chaos
def test_a_trigger_whose_start_goes_wrong_still_starts_its_pipeline_once(
    cluster, monkeypatch, tmp_path
):
    from fixtures.metadata import add_dependency, add_pipeline, add_task

    p, url, token, agent_dir = cluster
    # What a retry needs: none after a lost answer, and a start that never arrived is transient.
    retried = (("unanswered", "NONE"), ("killed", "ANY"), ("unsent", "TRANSIENT"))
    before = None
    with p.engine.begin() as conn:
        parent = add_pipeline(conn, "PARENT")
        for code, retry_on in retried:
            retry = {"RETRIES": "1", "RETRY_ON": retry_on, "RETRY_DELAY_SECONDS": "0"}
            task = add_task(conn, parent, code, "RUN_PIPELINE", TRIGGER_PIPELINE_CODE="P", **retry)
            if before is not None:
                add_dependency(conn, parent, task, before)
            before = task
    publish_project(p, agent_dir)
    controller = p.start("controller", "--no-ui")
    run = ("run", "--pipeline-code", "PARENT", "--init-only", "--run-key", "failing-starts")
    code, output = p.run(*run, "--reason", "test triggers whose start goes wrong")
    assert code == 0, output
    sent = tmp_path / "sent"
    sent.mkdir()
    (tmp_path / "sitecustomize.py").write_text(FAILING_TRIGGER_STARTS.format(sent=str(sent)))
    paths = [str(tmp_path), *filter(None, [os.environ.get("PYTHONPATH")])]
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(paths))
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token.token)
    agent = p.start("agent", "--api", url, "--project-dir", str(agent_dir), "--drain-seconds", "0")
    try:
        # An agent that stopped after one of them would never start the next.
        p.wait_for(
            "SELECT r.STATUS FROM AUD_PIPELINE_RUNS r JOIN CFG_PIPELINES c "
            "ON c.PIPELINE_ID=r.PIPELINE_ID WHERE c.PIPELINE_CODE='PARENT'",
            expected="SUCCESS",
            timeout=60,
        )
        assert agent.process.poll() is None
    except AssertionError as error:
        raise AssertionError(
            f"{error}\nagent:\n{agent.output}\ncontroller:\n{controller.output}"
        ) from error
    with p.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT k.TASK_CODE AS code, a.STATUS AS status FROM AUD_TASK_ATTEMPTS a "
                "JOIN AUD_TASK_RUNS t ON t.TASK_RUN_ID=a.TASK_RUN_ID "
                "JOIN CFG_TASKS k ON k.TASK_ID=t.TASK_ID "
                "WHERE k.TASK_TYPE='RUN_PIPELINE' ORDER BY a.ATTEMPT_ID"
            )
        ).all()
        started = conn.execute(
            text(
                "SELECT COUNT(*) FROM AUD_PIPELINE_RUNS r JOIN CFG_PIPELINES c "
                "ON c.PIPELINE_ID=r.PIPELINE_ID WHERE c.PIPELINE_CODE='P' AND r.STATUS='SUCCESS'"
            )
        ).scalar_one()
    assert [(row.code, row.status) for row in rows] == [
        ("unanswered", "HANDED_OFF"),
        ("killed", "FAILED"),
        ("killed", "HANDED_OFF"),
        ("unsent", "FAILED"),
        ("unsent", "HANDED_OFF"),
    ]
    assert started == 3
