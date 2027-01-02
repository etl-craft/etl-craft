"""Crash oracles shared by local and cloud warehouses."""

import json
import os
from uuid import uuid4

from sqlalchemy import text

from fixtures.landing import cli_writer, run_writer
from fixtures.lock_fencing import expire_leases


def check_landing_exit(w, monkeypatch, point):
    target = "landing_" + uuid4().hex[:12]
    monkeypatch.setenv(
        "ETL_CRAFT_TEST_PRIVACY_SECRET",
        os.environ.get("ETL_CRAFT_TEST_PRIVACY_SECRET", "landing-test-only"),
    )
    project, token = cli_writer(w, target)
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token)
    try:
        code, output = run_writer(w, project, "deploy", timeout=90)
        assert code == 0, output
        code, output = run_writer(
            w, project, "run", "--reason", "test requested run", "--pipeline-code", "P", timeout=120
        )
        assert code == 0, output
        before = w.rows(
            f"SELECT id,name,ec_task_run_id FROM {w.name(target)} WHERE ec_item_key='1'"
        )
        assert len(before) == 1
        with w.engine_db.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO CFG_TASK_PARAMETERS (TASK_ID,PARAMETER_NAME,PARAMETER_VALUE) "
                    "VALUES (:id,'INPUT_PARAMS',:params)"
                ),
                {"id": project.task_id, "params": json.dumps({"keys": ["0"], "value": "new"})},
            )
        assert run_writer(w, project, "deploy", timeout=90)[0] == 0
        code, output = run_writer(
            w,
            project,
            "run",
            "--reason",
            "test requested run",
            "--pipeline-code",
            "P",
            fault=point + ":kill",
            timeout=120,
        )
        assert code != 0, output
        with w.engine_db.connect() as conn:
            run_id = conn.execute(
                text("SELECT MAX(PIPELINE_RUN_ID) FROM AUD_PIPELINE_RUNS")
            ).scalar_one()
            successes = conn.execute(
                text(
                    "SELECT COUNT(*) FROM AUD_TASK_ITEMS i JOIN AUD_TASK_RUNS t "
                    "ON t.TASK_RUN_ID=i.TASK_RUN_ID WHERE t.PIPELINE_RUN_ID=:run "
                    "AND i.STATUS='SUCCESS'"
                ),
                {"run": run_id},
            ).scalar_one()
        assert successes == 0
        expire_leases(w.engine_db)
        code, output = run_writer(
            w,
            project,
            "run",
            "--pipeline-code",
            "P",
            "--run-id",
            str(run_id),
            "--task-code",
            "loader",
            "--rerun",
            "--reason",
            "Retry the injected landing crash",
            timeout=120,
        )
        assert code == 0, output
        assert w.rows(f"SELECT id,name FROM {w.name(target)} WHERE ec_item_key='0'") == [(0, "new")]
        assert (
            w.rows(f"SELECT id,name,ec_task_run_id FROM {w.name(target)} WHERE ec_item_key='1'")
            == before
        )
        assert not any(name.startswith("etl_landing_") for name in w.tables())
    finally:
        for command in reversed(project.processes):
            command.close()
        w.execute(f"DROP TABLE IF EXISTS {w.name(target)}")


def check_landing_inflight(w, monkeypatch):
    from fixtures.landing import install_inflight_barrier, kill_inflight

    target = "landing_" + uuid4().hex[:12]
    monkeypatch.setenv(
        "ETL_CRAFT_TEST_PRIVACY_SECRET",
        os.environ.get("ETL_CRAFT_TEST_PRIVACY_SECRET", "landing-test-only"),
    )
    project, token = cli_writer(w, target)
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token)
    try:
        assert run_writer(w, project, "deploy", timeout=90)[0] == 0
        code, output = run_writer(
            w, project, "run", "--reason", "test requested run", "--pipeline-code", "P", timeout=120
        )
        assert code == 0, output
        before = w.rows(
            f"SELECT id,name,ec_task_run_id FROM {w.name(target)} WHERE ec_item_key='1'"
        )
        marker = install_inflight_barrier(w, project)
        with w.engine_db.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO CFG_TASK_PARAMETERS (TASK_ID,PARAMETER_NAME,PARAMETER_VALUE) "
                    "VALUES (:id,'INPUT_PARAMS',:params)"
                ),
                {
                    "id": project.task_id,
                    "params": json.dumps({"keys": ["0"], "value": "new", "slow": True}),
                },
            )
        assert run_writer(w, project, "deploy", timeout=90)[0] == 0
        w.warehouse.dispose()
        command = project.start("run", "--reason", "test requested run", "--pipeline-code", "P")
        kill_inflight(w, project, marker)
        assert command.wait(timeout=120) != 0
        with w.engine_db.connect() as conn:
            run_id = conn.execute(
                text("SELECT MAX(PIPELINE_RUN_ID) FROM AUD_PIPELINE_RUNS")
            ).scalar_one()
        expire_leases(w.engine_db)
        code, output = run_writer(
            w,
            project,
            "run",
            "--pipeline-code",
            "P",
            "--run-id",
            str(run_id),
            "--task-code",
            "loader",
            "--rerun",
            "--reason",
            "Retry SIGKILL during landing",
            timeout=120,
        )
        assert code == 0, output
        assert w.rows(f"SELECT id,name FROM {w.name(target)} WHERE ec_item_key='0'") == [(0, "new")]
        assert (
            w.rows(f"SELECT id,name,ec_task_run_id FROM {w.name(target)} WHERE ec_item_key='1'")
            == before
        )
    finally:
        for command in reversed(project.processes):
            command.close()
        w.execute(f"DROP TABLE IF EXISTS {w.name(target)}")


def check_landing_after_rejects_crash(w, monkeypatch):
    """A crash between saving rejects and publishing heals on retry without doubling rejects."""
    target = "landing_" + uuid4().hex[:12]
    monkeypatch.setenv(
        "ETL_CRAFT_TEST_PRIVACY_SECRET",
        os.environ.get("ETL_CRAFT_TEST_PRIVACY_SECRET", "landing-test-only"),
    )
    project, token = cli_writer(w, target)
    monkeypatch.setenv("ETL_CRAFT_TOKEN", token)
    try:
        (project.config.python_scripts_dir / "load.py").write_text(
            """from etl_craft.scripting import ScriptResult

def run(task):
    def load(key):
        rows = [
            {"id": int(key), "name": task.input_params.get("value", "old")},
            {"id": "not-a-number", "name": "bad"},
        ]
        return ScriptResult(task.replace_landing(iter(rows), item_key=key))
    return task.fan_out(task.input_params.get("keys", ["0", "1"]), load,
                        max_parallel=1, max_items=4)
"""
        )
        with w.engine_db.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO CFG_LOAD_RULES (PIPELINE_ID, TASK_ID, COLUMN_NAME, PROBLEM, "
                    "ACTION, ROW_LIMIT, ACTIVE_FLAG) "
                    "VALUES (:pid, :tid, 'id', 'BAD_NUMBER', 'REJECT', '5', 'Y')"
                ),
                {"pid": w.pipeline_id, "tid": project.task_id},
            )
        code, output = run_writer(w, project, "deploy", timeout=90)
        assert code == 0, output
        code, output = run_writer(
            w, project, "run", "--reason", "seed with rejects", "--pipeline-code", "P", timeout=120
        )
        assert code == 0, output
        with w.engine_db.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO CFG_TASK_PARAMETERS (TASK_ID,PARAMETER_NAME,PARAMETER_VALUE) "
                    "VALUES (:id,'INPUT_PARAMS',:params)"
                ),
                {"id": project.task_id, "params": json.dumps({"keys": ["0"], "value": "new"})},
            )
        assert run_writer(w, project, "deploy", timeout=90)[0] == 0
        code, output = run_writer(
            w,
            project,
            "run",
            "--reason",
            "crash after rejects",
            "--pipeline-code",
            "P",
            fault="landing.after_rejects:kill",
            timeout=120,
        )
        assert code != 0, output
        # Target was NOT updated yet for item 0
        assert w.rows(f"SELECT id,name FROM {w.name(target)} WHERE ec_item_key='0'") == [(0, "old")]
        with w.engine_db.connect() as conn:
            run_id = conn.execute(
                text("SELECT MAX(PIPELINE_RUN_ID) FROM AUD_PIPELINE_RUNS")
            ).scalar_one()
        expire_leases(w.engine_db)
        code, output = run_writer(
            w,
            project,
            "run",
            "--pipeline-code",
            "P",
            "--run-id",
            str(run_id),
            "--task-code",
            "loader",
            "--rerun",
            "--reason",
            "Retry after rejects crash",
            timeout=120,
        )
        assert code == 0, output
        assert w.rows(f"SELECT id,name FROM {w.name(target)} WHERE ec_item_key='0'") == [(0, "new")]
        # Rejects for item 0 were replaced cleanly (1 row for item 0, 1 row for item 1)
        rej = sorted(
            w.rows(
                f"SELECT EC_ITEM_KEY, COUNT(*) FROM {w.name(target)}__rejects GROUP BY EC_ITEM_KEY"
            )
        )
        assert rej == [("0", 1), ("1", 1)]
    finally:
        for command in reversed(project.processes):
            command.close()
        w.execute(f"DROP TABLE IF EXISTS {w.name(target)}")
        w.execute(f"DROP TABLE IF EXISTS {w.name(target)}__rejects")
