"""Re-parse outcomes retain immutable working definitions without hiding failed pipelines."""

from dataclasses import replace

import pytest
import yaml
from sqlalchemy import text

from etl_craft.config.object_models import Artifacts
from etl_craft.core.actor import SYSTEM_ACTOR
from etl_craft.core.enums import ActionName, ApiRole, RunStatus
from etl_craft.core.errors import RunRefusedError
from etl_craft.engine import transitions
from etl_craft.engine.bundles import Bundle
from etl_craft.engine.reparses import admitted
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.services.operations.context import OperationContext
from fixtures.actions import act
from fixtures.engine_db import profile_block
from fixtures.metadata import add_dependency, add_pipeline, add_task


def project_files(engine_db, tmp_path):
    config = replace(
        engine_db.config,
        config_path=tmp_path / "craft-connector.yml",
        log_dir=tmp_path / "logs",
        artifacts=Artifacts((tmp_path / "store").as_uri()),
    )
    config.config_path.write_text(
        yaml.safe_dump(
            {
                "Secrets": {"Source_type": "ENVIRONMENT"},
                "Orchestration": {"Project": "default"},
                "Engine": {"dev": profile_block(config.engine, config.engine.schema)},
            },
            sort_keys=False,
        )
    )
    (tmp_path / "python_scripts").mkdir()
    script = tmp_path / "python_scripts" / "work.py"
    script.write_text(
        "from etl_craft.scripting import ScriptResult\n"
        "def run():\n    return ScriptResult(row_count=1)\n"
    )
    return config, script


@pytest.fixture
def reparse_project(engine_db, tmp_path):
    config, script = project_files(engine_db, tmp_path)
    with engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        add_task(conn, pipeline, "T", "PYTHON", SCRIPT_FILE="python_scripts/work.py")
    ctx = OperationContext(
        engine_db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN, project="default", project_id=1
    )
    act(
        ctx, ActionName.PROJECT_SET, project="default", governance="RELAXED", reason="Test re-parse"
    )
    return ctx, pipeline, script


def test_refresh_records_findings_deduplicates_snapshots_and_keeps_the_last_good_bundle(
    reparse_project,
):
    ctx, pipeline, script = reparse_project
    first = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    assert first.status == RunStatus.SUCCESS, first.findings
    script.write_text("def run(:\n    pass\n")
    failed = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    assert failed.status == RunStatus.FAILED
    assert any("work.py" in finding.message for finding in failed.findings)
    with ctx.engine.connect() as conn:
        snapshot, version, bundle_id = admitted(conn, pipeline)
        assert bundle_id == first.bundle_id
        assert version == first.metadata_version
        assert "CFG_TASKS" in snapshot
        stored = conn.execute(
            text(
                "SELECT REPARSE_ID AS id,METADATA_SNAPSHOT AS snapshot,"
                "SNAPSHOT_REPARSE_ID AS reference FROM AUD_PIPELINE_REPARSES "
                "ORDER BY REPARSE_ID"
            )
        ).all()
        assert stored[0].snapshot is not None
        assert stored[1].snapshot is None and stored[1].reference == stored[0].id
    history = act(ctx, ActionName.PIPELINE_REPARSE_HISTORY, pipeline_code="P")
    assert history.reparses[0].reparse_id == failed.reparse_id
    assert history.reparses[1].reparse_id == first.reparse_id


def test_new_run_uses_the_last_good_bundle_after_files_change_and_a_restart(reparse_project):
    ctx, pipeline, script = reparse_project
    before = script.read_bytes()
    first = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    script.write_text("def run(:\n    pass\n")
    act(ctx, ActionName.PIPELINE_REPARSE)
    ctx.engine.dispose()
    ctx.engine.update_execution_options(reparse_required=True)
    with ctx.engine.begin() as conn:
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        row = conn.execute(
            text(
                "SELECT BUNDLE_ID AS bundle_id,METADATA_VERSION AS version "
                "FROM AUD_PIPELINES_RUN_LOG WHERE PIPELINE_RUN_ID=:id"
            ),
            {"id": run},
        ).one()
        assert row.bundle_id == first.bundle_id
        assert row.version == first.metadata_version
        pinned = Bundle.load(conn, row.bundle_id)
    assert pinned.read(ctx.config, "python_scripts/work.py") == before


def test_pinned_tasks_write_relative_files_in_the_project_directory_not_the_bundle(
    reparse_project,
):
    ctx, pipeline, script = reparse_project
    script.write_text(
        "from pathlib import Path\nfrom etl_craft.scripting import ScriptResult\n"
        "def run():\n    Path('scratch.txt').write_text('first')\n"
        "    return ScriptResult(row_count=1)\n"
    )
    with ctx.engine.begin() as conn:
        first = conn.execute(text("SELECT TASK_ID FROM CFG_TASKS")).scalar_one()
        second = add_task(conn, pipeline, "T2", "PYTHON", SCRIPT_FILE="python_scripts/work.py")
        add_dependency(conn, pipeline, second, first)
    bundle = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0].bundle_id
    ctx.engine.update_execution_options(reparse_required=True)
    outcome = act(ctx, ActionName.RUN, pipeline_code="P", reason="test requested run")
    assert outcome.status == RunStatus.SUCCESS, outcome
    assert (ctx.config.project_dir / "scratch.txt").read_text() == "first"
    with ctx.engine.connect() as conn:
        root = Bundle.load(conn, bundle).materialize(ctx.config)
    assert not (root / "scratch.txt").exists()


def test_never_passed_and_blocked_refreshes_refuse_with_findings_and_remedy(reparse_project):
    ctx, pipeline, script = reparse_project
    script.unlink()
    failed = act(ctx, ActionName.PIPELINE_REPARSE)
    assert failed.failed
    with (
        ctx.engine.connect() as conn,
        pytest.raises(RunRefusedError, match="no version has passed yet") as error,
    ):
        admitted(conn, pipeline)
    assert "work.py" in str(error.value)
    assert "etl-craft pipelines re-parse" in str(error.value)
    script.write_text(
        "from etl_craft.scripting import ScriptResult\n"
        "def run():\n    return ScriptResult(row_count=0)\n"
    )
    assert not act(ctx, ActionName.PIPELINE_REPARSE).failed
    with ctx.engine.begin() as conn:
        conn.execute(
            text("UPDATE CFG_PIPELINES SET BLOCK_ON_REPARSE_ERROR='Y' WHERE PIPELINE_ID=:id"),
            {"id": pipeline},
        )
    script.unlink()
    assert act(ctx, ActionName.PIPELINE_REPARSE).failed
    with (
        ctx.engine.connect() as conn,
        pytest.raises(RunRefusedError, match="BLOCK_ON_REPARSE_ERROR=Y"),
    ):
        admitted(conn, pipeline)


def test_refresh_retention_keeps_latest_and_last_good_snapshots(reparse_project):
    from datetime import UTC, datetime, timedelta

    from etl_craft.services.retention import retaining

    ctx, pipeline, script = reparse_project
    first = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    expired = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    second = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    with ctx.engine.begin() as conn:
        conn.execute(
            text("UPDATE CFG_PIPELINES SET DESCRIPTION='bad version' WHERE PIPELINE_ID=:id"),
            {"id": pipeline},
        )
    script.unlink()
    failed = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    cutoff = datetime.now(UTC) + timedelta(days=30)
    from etl_craft.engine.queries import statement

    with selected_project(1), retaining(), ctx.engine.begin() as conn:
        conn.execute(
            statement(conn, "retention_aud_pipeline_reparses"), {"cutoff": cutoff, "project_id": 1}
        )
    with ctx.engine.connect() as conn:
        kept = set(
            conn.execute(text("SELECT REPARSE_ID AS id FROM AUD_PIPELINE_REPARSES")).scalars()
        )
        assert {first.reparse_id, second.reparse_id, failed.reparse_id} <= kept
        assert expired.reparse_id not in kept
        assert admitted(conn, pipeline)[2] == second.bundle_id
    # The first snapshot owns the second result's image and must survive despite its age.
    with ctx.engine.connect() as conn:
        images = conn.execute(
            text(
                "SELECT METADATA_SNAPSHOT AS snapshot FROM AUD_PIPELINE_REPARSES "
                "WHERE REPARSE_ID=:id"
            ),
            {"id": first.reparse_id},
        ).scalar_one()
    assert images is not None


def test_unchanged_refresh_preserves_findings_and_reports_changed_files(reparse_project):
    ctx, _, script = reparse_project
    first = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    second = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    assert first.changed
    assert not second.changed
    assert second.bundle_id == first.bundle_id
    assert second.previous_reparsed_at == first.reparsed_at
    script.write_text("def run(:\n    pass\n")
    broken = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    assert broken.changed
    assert "files: python_scripts/work.py" in broken.changes
    unchanged = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    assert not unchanged.changed
    assert unchanged.status == RunStatus.FAILED
    assert unchanged.findings == broken.findings


@pytest.fixture
def relaxed_cli_project(cli_project):
    code, output = cli_project.run(
        "project",
        "set",
        "--project",
        "default",
        "--governance",
        "RELAXED",
        "--reason",
        "Exercise standalone re-parse",
    )
    assert code == 0, output
    return cli_project


def test_refresh_cli_reports_unchanged_results_in_text_and_json(relaxed_cli_project):
    import json

    project = relaxed_cli_project
    code, output = project.run("pipelines", "re-parse")
    assert code == 0, output
    assert "P: no changes since the last re-parse at" in output
    code, output = project.run("pipelines", "re-parse", "--format", "json")
    assert code == 0, output
    assert json.loads(output)["reparses"][0]["changed"] is False
    (project.config.python_scripts_dir / "load.py").write_text("def run(:\n    pass\n")
    code, output = project.run("pipelines", "re-parse")
    assert code != 0
    assert "files: python_scripts/load.py" in output
    code, output = project.run("pipelines", "re-parse")
    assert code != 0
    assert "no changes since the last re-parse" in output
    assert "load.py" in output


def test_refresh_retention_releases_only_unreferenced_bundle_objects(reparse_project):
    from datetime import UTC, datetime, timedelta
    from pathlib import Path

    from etl_craft.core.text import sha256_hex
    from etl_craft.engine.project_files import collect
    from etl_craft.services.operations.bundles import PublishBundle, publish
    from etl_craft.services.retention import retaining
    from etl_craft.services.retention_bundles import cleanup_bundles

    ctx, _, script = reparse_project
    obsolete_bytes = b"def run(task):\n    return None\n"
    script.write_bytes(obsolete_bytes)
    obsolete = publish(ctx, PublishBundle(files=collect(ctx.config.project_dir)))
    script.write_text("def run(task):\n    return 1\n")
    good = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    config = replace(ctx.config, retention=replace(ctx.config.retention, config_history_days=1))
    with retaining(), selected_project(1):
        assert (
            cleanup_bundles(
                ctx.engine, config, datetime.now(UTC) + timedelta(days=2), dry_run=False
            )
            == 1
        )
    with ctx.engine.connect() as conn:
        retained = Bundle.load(conn, good.bundle_id)
        assert retained.read(config, "python_scripts/work.py") == script.read_bytes()
        assert (
            conn.execute(
                text("SELECT COUNT(*) AS count FROM AUD_PROJECT_BUNDLES WHERE BUNDLE_ID=:id"),
                {"id": obsolete.bundle_id},
            ).scalar_one()
            == 0
        )
    assert not (
        Path(config.artifacts.store.removeprefix("file://"))
        / "objects"
        / sha256_hex(obsolete_bytes)
    ).exists()


def test_refresh_api_requires_project_management_and_history_requires_view(reparse_project):
    from fastapi.testclient import TestClient

    from etl_craft.api.app import create_app
    from etl_craft.services.operations.actions import ACTIONS, action_path

    ctx, _, _ = reparse_project
    admin = act(ctx, ActionName.TOKEN_CREATE, name="re-parse-admin", role=ApiRole.ADMIN)
    viewer = act(ctx, ActionName.TOKEN_CREATE, name="re-parse-viewer", role=ApiRole.VIEWER)
    manager = act(ctx, ActionName.TOKEN_CREATE, name="re-parse-manager", role=ApiRole.VIEWER)
    accounts = (("re-parse-viewer", "CAN_VIEW"), ("re-parse-manager", "CAN_MANAGE"))
    for account, permission in accounts:
        act(
            ctx,
            ActionName.ACCESS_GRANT,
            project="default",
            account=account,
            role=permission,
            reason="re-parse test",
        )
    client = TestClient(create_app(ctx))
    route = action_path(ACTIONS[ActionName.PIPELINE_REPARSE]).format(project="default")
    read = action_path(ACTIONS[ActionName.PIPELINE_REPARSE_HISTORY]).format(project="default")
    assert client.post(route, json={}).status_code == 401
    for token, expected in ((viewer.token, 403), (manager.token, 200), (admin.token, 200)):
        response = client.post(route, json={}, headers={"Authorization": "Bearer " + token})
        assert response.status_code == expected, response.text
    response = client.get(read, headers={"Authorization": "Bearer " + viewer.token})
    assert response.status_code == 200, response.text
    assert response.json()["reparses"]


def test_concurrent_refreshes_serialize_and_share_one_snapshot(reparse_project):
    from etl_craft.services.operations import pipeline_reparse
    from fixtures.races import two_at_once

    ctx, pipeline, _ = reparse_project
    results = two_at_once(
        lambda: act(ctx, ActionName.PIPELINE_REPARSE),
        lambda: act(ctx, ActionName.PIPELINE_REPARSE),
        at=(pipeline_reparse, "reparse"),
    )
    assert all(not result.failed for result in results)
    assert {result.reparses[0].changed for result in results} == {True, False}
    with ctx.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT METADATA_SNAPSHOT AS snapshot,SNAPSHOT_REPARSE_ID AS reference "
                "FROM AUD_PIPELINE_REPARSES WHERE PIPELINE_ID=:id ORDER BY REPARSE_ID"
            ),
            {"id": pipeline},
        ).all()
        assert len(rows) == 2
        assert rows[0].snapshot is not None and rows[0].reference is None
        assert rows[1].snapshot is None and rows[1].reference is not None


@pytest.mark.parametrize("problem", ["cycle", "parameter", "missing script"])
def test_failed_refresh_lists_metadata_findings_without_losing_the_last_good_version(
    reparse_project, problem
):
    from fixtures.metadata import add_dependency

    ctx, pipeline, script = reparse_project
    good = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    if problem == "missing script":
        script.unlink()
    else:
        with ctx.engine.begin() as conn:
            task = conn.execute(
                text("SELECT TASK_ID AS task_id FROM CFG_TASKS WHERE PIPELINE_ID=:pipeline"),
                {"pipeline": pipeline},
            ).scalar_one()
            if problem == "cycle":
                other = add_task(
                    conn, pipeline, "OTHER", "PYTHON", SCRIPT_FILE="python_scripts/work.py"
                )
                add_dependency(conn, pipeline, task, other)
                name = conn.execute(
                    text("SELECT TASK_CODE AS code FROM CFG_TASKS WHERE TASK_ID=:task"),
                    {"task": task},
                ).scalar_one()
                conn.execute(
                    text("UPDATE CFG_TASKS SET RUN_CONDITION=:condition WHERE TASK_ID=:task"),
                    {"task": other, "condition": f"{name}.SUCCESS"},
                )
            else:
                conn.execute(
                    text(
                        "INSERT INTO CFG_TASK_PARAMETERS (TASK_ID,PARAMETER_NAME,PARAMETER_VALUE) "
                        "VALUES (:task,'TASK_TIMEOUT_SECONDS','soon')"
                    ),
                    {"task": task},
                )
    failed = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    assert failed.status == RunStatus.FAILED
    expected = {"cycle": "cycle", "parameter": "soon", "missing script": "work.py"}[problem]
    assert any(expected in finding.message for finding in failed.findings)
    assert all(finding.file and finding.remedy and finding.value for finding in failed.findings)
    with ctx.engine.connect() as conn:
        assert admitted(conn, pipeline)[2] == good.bundle_id
    listed = act(ctx, ActionName.PIPELINES)
    assert any(row.pipeline_code == "P" for row in listed.pipelines)


@pytest.mark.parametrize(
    "empty_engine_db",
    [pytest.param("postgresql", marks=pytest.mark.engine_postgres)],
    indirect=True,
)
def test_controller_refreshes_postgres_direct_edits_without_polling_files(reparse_project):
    import threading
    from contextvars import Context

    from etl_craft.controller.reparse import reparse_due

    ctx, pipeline, _ = reparse_project
    good = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    act(
        ctx,
        ActionName.PROJECT_SET,
        project="default",
        reason="direct edit test",
        environment_type="DEV",
        governance="RELAXED",
    )

    def edit():
        with ctx.engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE CFG_PIPELINES SET DESCRIPTION='directly changed' WHERE PIPELINE_ID=:id"
                ),
                {"id": pipeline},
            )

    Context().run(edit)
    act(
        ctx,
        ActionName.PROJECT_SET,
        project="default",
        governance="STRICT",
        reason="Close direct editing before the controller sees the change",
    )
    reparse_due(ctx, threading.Event())
    history = act(ctx, ActionName.PIPELINE_REPARSE_HISTORY, pipeline_code="P")
    assert len(history.reparses) == 2
    assert history.reparses[0].metadata_version != good.metadata_version
    assert history.reparses[0].status == RunStatus.SUCCESS
    reparse_due(ctx, threading.Event())
    assert len(act(ctx, ActionName.PIPELINE_REPARSE_HISTORY, pipeline_code="P").reparses) == 2


@pytest.mark.parametrize(
    "empty_engine_db", [pytest.param("sqlite", marks=pytest.mark.engine_sqlite)], indirect=True
)
def test_sqlite_default_artifacts_survive_restart_and_execute_the_passing_bundle(reparse_project):
    ctx, _, script = reparse_project
    ctx = replace(ctx, config=replace(ctx.config, artifacts=Artifacts(None)))
    first = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    with ctx.engine.connect() as conn:
        bundle = Bundle.load(conn, first.bundle_id)
        assert bundle.store == (ctx.config.project_dir / ".etl-craft" / "artifacts").as_uri()
    script.unlink()
    ctx.engine.dispose()
    ctx.engine.update_execution_options(reparse_required=True)
    outcome = act(ctx, ActionName.RUN, pipeline_code="P", reason="test requested run")
    assert outcome.status == RunStatus.SUCCESS, outcome
    with ctx.engine.connect() as conn:
        assert (
            conn.execute(text("SELECT ROWS_WRITTEN AS count FROM AUD_TASK_RUN_LOG")).scalar_one()
            == 1
        )


def test_broken_sql_refresh_records_the_file_and_keeps_the_pipeline_listed(relaxed_cli_project):
    from etl_craft.config import load_config

    project = relaxed_cli_project
    sql = project.config.project_dir / "sql_scripts" / "bad.sql"
    sql.parent.mkdir(exist_ok=True)
    sql.write_text("SELECT * FROM\n")
    with project.engine.begin() as conn:
        add_task(
            conn,
            project.pipeline_id,
            "BAD_SQL",
            "SQL",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT="main.bad_reparse",
            SCRIPT_FILE="sql_scripts/bad.sql",
        )
    ctx = OperationContext(
        project.engine,
        load_config(project.config.config_path),
        SYSTEM_ACTOR,
        role=ApiRole.ADMIN,
        project="default",
        project_id=1,
    )
    result = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    assert result.status == RunStatus.FAILED, result
    assert any(finding.file.endswith("bad.sql") for finding in result.findings), result.findings
    assert any(row.pipeline_code == "P" for row in act(ctx, ActionName.PIPELINES).pipelines)
    from etl_craft.services.validate import validate

    report = validate(ctx.engine, ctx.config)
    assert report.failed
    for required in ("sql_scripts/bad.sql", "line 1", "column", "sqlglot", "duckdb", "SQL_SCRIPT"):
        assert any(required in finding.message for finding in result.findings)
        assert any(required in finding.message for finding in report.findings)
    ctx.engine.update_execution_options(reparse_required=True)
    outcome = act(ctx, ActionName.RUN, pipeline_code="P", reason="test requested run")
    assert outcome.status == RunStatus.SUCCESS, outcome


def test_sql_script_refresh_does_not_require_sqlglot_to_parse_unmanaged_statements(
    relaxed_cli_project,
):
    project = relaxed_cli_project
    script = project.config.project_dir / "sql_scripts" / "vendor.sql"
    script.parent.mkdir(exist_ok=True)
    script.write_text("SELECT * FROM\n")
    with project.engine.begin() as conn:
        add_task(
            conn, project.pipeline_id, "VENDOR", "SQL_SCRIPT", SCRIPT_FILE="sql_scripts/vendor.sql"
        )
    ctx = OperationContext(
        project.engine,
        project.config,
        SYSTEM_ACTOR,
        role=ApiRole.ADMIN,
        project="default",
        project_id=1,
    )
    result = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    assert result.status == RunStatus.SUCCESS, result.findings


def test_bundle_upload_does_not_hold_an_engine_db_write_transaction(reparse_project):
    from etl_craft.engine.artifacts import ArtifactStore
    from etl_craft.engine.project_files import collect
    from etl_craft.services.operations.bundles import PublishBundle, publish
    from fixtures.races import paused_after

    ctx, pipeline, _ = reparse_project
    request = PublishBundle(files=collect(ctx.config.project_dir))
    with (
        paused_after(
            lambda: publish(ctx, request),
            owner=ArtifactStore,
            name="write",
            when=lambda store, *_: store.location == ctx.config.artifacts.store,
        ),
        ctx.engine.begin() as conn,
    ):
        conn.execute(
            text("UPDATE CFG_PIPELINES SET DESCRIPTION='work continues' WHERE PIPELINE_ID=:id"),
            {"id": pipeline},
        )


def test_admission_uses_the_passing_bundles_gate_policy(reparse_project):
    from etl_craft.core.enums import GatePolicy
    from etl_craft.execution.run_start import prepare

    ctx, _, script = reparse_project
    raw = yaml.safe_load(ctx.config.config_path.read_text())
    raw["Orchestration"]["Dependency_gates"] = "WARN"
    ctx.config.config_path.write_text(yaml.safe_dump(raw, sort_keys=False))
    assert not act(ctx, ActionName.PIPELINE_REPARSE).failed
    raw["Orchestration"]["Dependency_gates"] = "OFF"
    ctx.config.config_path.write_text(yaml.safe_dump(raw, sort_keys=False))
    script.write_text("def run(:\n")
    assert act(ctx, ActionName.PIPELINE_REPARSE).failed
    ctx.engine.update_execution_options(reparse_required=True)
    _, _, pinned = prepare(ctx.engine, ctx.config, "P")
    assert pinned.dependency_gates == GatePolicy.WARN


def test_concurrent_admission_pins_the_passing_refresh_once(reparse_project):
    from etl_craft.core.errors import RunStateError
    from etl_craft.engine import runlog
    from etl_craft.execution.run_start import init_pipeline_run
    from fixtures.races import two_at_once

    ctx, _, _ = reparse_project
    good = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    ctx.engine.update_execution_options(reparse_required=True)

    def initialize(key):
        try:
            return init_pipeline_run(
                ctx.engine, ctx.config, "P", selector=runlog.RunSelector(run_key=key)
            )
        except RunStateError as error:
            return error

    results = two_at_once(
        lambda: initialize("first"),
        lambda: initialize("second"),
        at="etl_craft.execution.run_start.check_gate_now",
    )
    assert sum(isinstance(result, RunStateError) for result in results) == 1
    with ctx.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT STATUS AS status,METADATA_VERSION AS version,BUNDLE_ID AS bundle_id "
                "FROM AUD_PIPELINES_RUN_LOG"
            )
        ).all()
        assert sum(row.status == RunStatus.IN_PROGRESS for row in rows) == 1
        assert all(
            row.version == good.metadata_version and row.bundle_id == good.bundle_id for row in rows
        )


def test_validate_warehouse_probe_does_not_hold_an_engine_db_writer(cli_project):
    from etl_craft.services.validate import validate
    from fixtures.metadata import add_source_column

    project = cli_project
    with project.engine.begin() as conn:
        add_source_column(conn, "main.source_contract", "id", "INTEGER", 1)
    result = validate(project.engine, project.config)
    assert not any("database is locked" in finding.message for finding in result.findings)
    assert not result.failed, result.findings


def test_bundle_retention_keeps_objects_referenced_through_a_store_alias(reparse_project):
    from datetime import UTC, datetime, timedelta

    from etl_craft.engine.project_files import collect
    from etl_craft.services.operations.bundles import PublishBundle, publish
    from etl_craft.services.retention import retaining
    from etl_craft.services.retention_bundles import cleanup_bundles

    ctx, _, script = reparse_project
    alias = replace(
        ctx,
        config=replace(
            ctx.config,
            artifacts=replace(ctx.config.artifacts, store=ctx.config.artifacts.store + "/"),
        ),
    )
    publish(alias, PublishBundle(files=collect(ctx.config.project_dir)))
    good = act(ctx, ActionName.PIPELINE_REPARSE).reparses[0]
    config = replace(ctx.config, retention=replace(ctx.config.retention, config_history_days=1))
    with retaining(), selected_project(1):
        assert (
            cleanup_bundles(
                ctx.engine, config, datetime.now(UTC) + timedelta(days=2), dry_run=False
            )
            == 1
        )
    with ctx.engine.connect() as conn:
        assert (
            Bundle.load(conn, good.bundle_id).read(config, "python_scripts/work.py")
            == script.read_bytes()
        )


def test_refresh_between_preflight_and_admission_uses_the_admitted_gate_policy(
    reparse_project, monkeypatch
):
    from etl_craft.core.enums import GatePolicy
    from etl_craft.execution import run_start

    ctx, _, _ = reparse_project
    raw = yaml.safe_load(ctx.config.config_path.read_text())
    raw["Orchestration"]["Dependency_gates"] = "WARN"
    ctx.config.config_path.write_text(yaml.safe_dump(raw, sort_keys=False))
    assert not act(ctx, ActionName.PIPELINE_REPARSE).failed
    ctx.engine.update_execution_options(reparse_required=True)
    select = run_start._select_run
    check = run_start.check_gate_now
    policies = []

    def publish_after_preflight(*args, **kwargs):
        selected = select(*args, **kwargs)
        raw["Orchestration"]["Dependency_gates"] = "OFF"
        ctx.config.config_path.write_text(yaml.safe_dump(raw, sort_keys=False))
        assert not act(ctx, ActionName.PIPELINE_REPARSE).failed
        return selected

    def observed(*args, **kwargs):
        policies.append(kwargs["policy"])
        return check(*args, **kwargs)

    monkeypatch.setattr(run_start, "_select_run", publish_after_preflight)
    monkeypatch.setattr(run_start, "check_gate_now", observed)
    outcome = run_start.init_pipeline_run(ctx.engine, ctx.config, "P")
    assert outcome.status == RunStatus.IN_PROGRESS
    assert policies == [GatePolicy.OFF]


def test_manual_selection_uses_the_last_passing_refresh_before_creating_a_run(cli_project):
    project = cli_project
    with project.engine.begin() as conn:
        add_task(conn, project.pipeline_id, "NEW", "ALERT")
    code, output = project.run(
        "run",
        "--reason",
        "test requested run",
        "--pipeline-code",
        "P",
        "--task-code",
        "NEW",
        "--standalone",
    )
    assert code != 0, output
    assert "NEW" in output
    with project.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM AUD_PIPELINES_RUN_LOG")).scalar_one() == 0


def test_one_pipeline_re_parse_sees_an_upstream_writers_breaking_change_and_nothing_else(
    reparse_project, monkeypatch
):
    from etl_craft.handlers import lineage, lineage_scope
    from etl_craft.services import validate
    from fixtures.metadata import add_source_column

    ctx, _pipeline, _script = reparse_project
    with ctx.engine.begin() as conn, selected_project(1):
        add_source_column(conn, "raw.src", "id", "INT", 1)
        add_source_column(conn, "raw.src", "name", "TEXT", 2)
        upstream = add_pipeline(conn, "UP")
        writer = add_task(
            conn,
            upstream,
            "load",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT="stage.t",
            SELECT_QUERY="SELECT id, name FROM raw.src",
        )
        add_task(
            conn,
            add_pipeline(conn, "DOWN"),
            "read",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT="mart.t",
            SELECT_QUERY="SELECT name FROM stage.t",
        )
        add_task(
            conn,
            add_pipeline(conn, "OTHER"),
            "broken",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT="mart.other",
            SELECT_QUERY="SELECT missing FROM raw.src",
        )

    def findings(pipeline=None):
        results = act(ctx, ActionName.PIPELINE_REPARSE, pipeline_code=pipeline).reparses
        return {r.pipeline_code: sorted(f.message for f in r.findings) for r in results}

    whole = findings()
    assert findings("DOWN") == {"DOWN": whole["DOWN"]}
    assert not any("missing" in message or "name" in message for message in whole["DOWN"])
    assert any("missing" in message for message in whole["OTHER"])
    with ctx.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE CFG_TASK_PARAMETERS SET PARAMETER_VALUE='SELECT id FROM raw.src' "
                "WHERE TASK_ID=:task AND PARAMETER_NAME='SELECT_QUERY'"
            ),
            {"task": writer},
        )
    checked, traced = [], []
    task = validate._task
    monkeypatch.setattr(
        validate,
        "_task",
        lambda conn, config, data, row, report: (
            checked.append(row.label) or task(conn, config, data, row, report)
        ),
    )
    closure = lineage_scope.upstream_tasks
    monkeypatch.setattr(
        lineage,
        "upstream_tasks",
        lambda *args: traced.extend(closure(*args)) or closure(*args),
    )
    scoped = findings("DOWN")["DOWN"]
    assert checked == ["DOWN.read"]
    assert sorted(f"{ref.pipeline_code}.{ref.task_code}" for ref, _ in traced) == [
        "DOWN.read",
        "UP.load",
    ]
    monkeypatch.undo()
    assert any("name" in message for message in scoped), scoped
    assert scoped == findings()["DOWN"]
