"""S7.BO.2 errors as types: findings 6, 7, 8, 9 and 18 without message-text decisions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from sqlalchemy import text

from etl_craft.cli import main as cli_main
from etl_craft.config import load_config
from etl_craft.config.project import project_config
from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.api_errors import response_error
from etl_craft.core.enums import (
    ApiRole,
    GapState,
    Handler,
    RunStatus,
    SqlAction,
)
from etl_craft.core.errors import (
    ConditionError,
    ConfigurationError,
    ExitCode,
    SqlGuardError,
)
from etl_craft.engine.connection import engine_db
from etl_craft.engine.repository.pauses import record_pause
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.engine.schema import init_db
from etl_craft.handlers.registry import TaskContext
from etl_craft.handlers.sql.spec import read_sql_task
from etl_craft.services.catalog.collect import build_catalog
from etl_craft.services.catalog.gaps import gap_snapshot
from etl_craft.services.catalog.live import definition_problem
from etl_craft.services.operations import pipeline_reparse
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.pipeline_reparse import ReparseInput
from fixtures.metadata import add_pipeline, add_task

pytestmark = pytest.mark.unit


def _sqlite_project(tmp_path: Path) -> tuple[Path, object]:
    config_path = tmp_path / "craft-connector.yml"
    config_path.write_text(
        yaml.safe_dump(
            {
                "Secrets": {"Source_type": "ENVIRONMENT"},
                "Orchestration": {"Project": "default"},
                "Engine": {"dev": {"Jdbc_url": "jdbc:sqlite:engine.db", "Schema": "main"}},
            },
            sort_keys=False,
        )
    )
    config = load_config(config_path)
    engine = engine_db(config)
    with acting_as(SYSTEM_ACTOR):
        init_db(engine)
    return config_path, engine


def test_finding_6_scheduled_resume_uses_typed_error_and_fields(tmp_path, monkeypatch, capsys):
    from etl_craft.core.errors import ResumeChoiceRequiredError

    config_path, engine = _sqlite_project(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    try:
        with acting_as(SYSTEM_ACTOR), selected_project(1), engine.begin() as conn:
            pipeline = add_pipeline(conn, "P_SCHED")
            conn.execute(
                text(
                    "UPDATE CFG_PIPELINES SET RUN_SCHEDULE = '0 * * * *', "
                    "SCHEDULE_TIMEZONE = 'UTC', CATCHUP_FLAG = 'Y', MAX_CATCHUP_RUNS = 3 "
                    "WHERE PIPELINE_ID = :pid"
                ),
                {"pid": pipeline},
            )
            record_pause(
                conn,
                pipeline,
                "ops",
                "maintenance",
                now=datetime.now(UTC) - timedelta(hours=2),
            )
    finally:
        engine.dispose()

    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("AdminPass12345!\n"))
    assert (
        cli_main(["--config", str(config_path), "setup", "--admin-name", "ops", "--password-stdin"])
        == 0
    )
    monkeypatch.setattr("sys.stdin", io.StringIO("AdminPass12345!\n"))
    assert (
        cli_main(["--config", str(config_path), "login", "--name", "ops", "--password-stdin"]) == 0
    )
    capsys.readouterr()

    # Non-interactive CLI exits with RESUME_CHOICE_REQUIRED (38), not generic USAGE (2).
    monkeypatch.setattr("etl_craft.cli.commands.pause.can_prompt", lambda: False)
    code = cli_main(
        [
            "--config",
            str(config_path),
            "resume",
            "--pipeline-code",
            "P_SCHED",
            "--reason",
            "back online",
        ]
    )
    assert code == ExitCode.RESUME_CHOICE_REQUIRED
    err_text = capsys.readouterr().err
    assert "P_SCHED" in err_text
    assert "catch-up" in err_text

    # API error round-trip preserves ResumeChoiceRequiredError and its missed-tick plan.
    rebuilt = response_error(
        400,
        (
            '{"error": "ResumeChoiceRequiredError", "message": "choose then", '
            f'"exit_code": {int(ExitCode.RESUME_CHOICE_REQUIRED)}, '
            '"pipeline_code": "P_SCHED", '
            '"missed_ticks": ["2026-12-22T10:00:00+00:00"]}'
        ).encode(),
        "http://api.test",
    )
    assert isinstance(rebuilt, ResumeChoiceRequiredError)
    assert rebuilt.pipeline_code == "P_SCHED"
    assert rebuilt.missed_ticks == ("2026-12-22T10:00:00+00:00",)

    # Interactive CLI prompts based on the typed error even when message text has no keyword.
    monkeypatch.setattr("etl_craft.cli.commands.pause.can_prompt", lambda: True)
    calls: list[object] = []

    def fake_call(_args, _action, req):
        calls.append(req)
        if req.then is None:
            raise ResumeChoiceRequiredError(
                "opaque message without keyword",
                pipeline_code="P_SCHED",
                missed_ticks=("2026-12-22T10:00:00+00:00",),
            )
        from etl_craft.services.operations.models import OperationResult

        return OperationResult(RunStatus.SUCCESS, "P_SCHED: resumed; then=wait", 1, "P_SCHED")

    monkeypatch.setattr("etl_craft.cli.commands.pause.call", fake_call)
    monkeypatch.setattr("builtins.input", lambda: "wait")
    code = cli_main(
        [
            "--config",
            str(config_path),
            "resume",
            "--pipeline-code",
            "P_SCHED",
            "--reason",
            "back online",
        ]
    )
    assert code == ExitCode.SUCCESS
    assert len(calls) == 2
    assert str(calls[1].then) == "wait"


def test_finding_7_reparse_reads_condition_error_column_not_message_text(tmp_path, monkeypatch):
    config_path, engine = _sqlite_project(tmp_path)
    config = load_config(config_path)
    try:
        with acting_as(SYSTEM_ACTOR), selected_project(1), engine.begin() as conn:
            add_pipeline(conn, "P_COND")
            conn.execute(
                text("UPDATE CFG_PROJECTS SET GOVERNANCE = 'RELAXED' WHERE PROJECT_ID = 1")
            )

        def broken_derive(_conn, _project_id):
            raise ConditionError(
                "pipeline reference cannot be resolved",
                column="START_CONDITION",
                object_name="P_COND",
            )

        monkeypatch.setattr(pipeline_reparse, "derive_edges", broken_derive)
        ctx = OperationContext(
            engine=engine,
            config=config,
            actor=SYSTEM_ACTOR,
            role=ApiRole.ADMIN,
            project="default",
            project_id=1,
        )
        with acting_as(SYSTEM_ACTOR), selected_project(1):
            result = pipeline_reparse.reparse(ctx, ReparseInput(pipeline_code="P_COND"))
        assert len(result.reparses) == 1
        finding = next(f for f in result.reparses[0].findings if "pipeline reference" in f.message)
        assert finding.file == "Engine DB (pipelines.csv)"
        assert "START_CONDITION" in finding.remedy
    finally:
        engine.dispose()


def test_finding_8_rule_flags_raises_with_task_context_at_source(tmp_path):
    config_path, engine = _sqlite_project(tmp_path)
    config = load_config(config_path)
    engine.dispose()

    bad_scope = TaskContext(
        config=config,
        pipeline_id=1,
        pipeline_code="P_SQL",
        task_id=1,
        task_code="load_fact",
        pipeline_run_id=1,
        task_run_id=1,
        attempt=1,
        refresh_type="NORMAL",
        handler=Handler.SQL,
        task_params={
            "SQL_ACTION": SqlAction.CREATE_TABLE,
            "TARGET_OBJECT": "dm.fact",
            "SELECT_QUERY": "SELECT * FROM $$rule_flags(upstream, NOT_A_TYPE)",
        },
    )
    with pytest.raises(SqlGuardError) as exc_info:
        read_sql_task(bad_scope)
    assert str(exc_info.value).startswith("P_SQL.load_fact: ")

    # A non-rule_flags SqlGuardError whose message mentions $$rule_flags is NOT re-prefixed.
    bad_target = TaskContext(
        config=config,
        pipeline_id=1,
        pipeline_code="P_SQL",
        task_id=2,
        task_code="bad_target",
        pipeline_run_id=1,
        task_run_id=2,
        attempt=1,
        refresh_type="NORMAL",
        handler=Handler.SQL,
        task_params={
            "SQL_ACTION": SqlAction.CREATE_TABLE,
            "TARGET_OBJECT": "$$rule_flags",
            "SELECT_QUERY": "SELECT 1 AS id",
        },
    )
    with pytest.raises(SqlGuardError) as target_exc:
        read_sql_task(bad_target)
    assert not str(target_exc.value).startswith("P_SQL.bad_target: ")


def test_finding_9_catalog_gaps_uses_typed_warehouse_findings(tmp_path):
    from etl_craft.core.enums_catalog import WarehouseFindingKind
    from etl_craft.services.catalog.gaps import WarehouseFinding

    config_path, engine = _sqlite_project(tmp_path)
    config = load_config(config_path)
    try:
        with acting_as(SYSTEM_ACTOR), selected_project(1), engine.begin() as conn:
            pipeline = add_pipeline(conn, "P_CAT")
            add_task(
                conn,
                pipeline,
                "make_orders",
                Handler.SQL,
                SQL_ACTION="CREATE_TABLE",
                TARGET_OBJECT="dm.orders",
                SELECT_QUERY="SELECT 1 AS id",
            )
        with acting_as(SYSTEM_ACTOR), selected_project(1):
            catalog = build_catalog(engine, config, with_warehouse=True)
        table = catalog.tables["dm.orders"]
        assert table.warehouse_findings
        assert all(isinstance(f, WarehouseFinding) for f in table.warehouse_findings)
        assert table.warehouse_findings[0].kind == WarehouseFindingKind.UNAVAILABLE

        # Even without the legacy "comparison unavailable:" text prefix, typed kind drives state.
        table.warehouse_findings = [
            WarehouseFinding(WarehouseFindingKind.UNAVAILABLE, "warehouse offline")
        ]
        table.warehouse_checked = False
        snapshot = gap_snapshot(catalog)
        object_record = next(
            r for r in snapshot.records if r.table == "dm.orders" and r.column is None
        )
        assert object_record.state == GapState.UNAVAILABLE
        assert object_record.reason == "warehouse offline"
        problem = definition_problem(table)
        assert problem is not None and "warehouse offline" in problem
    finally:
        engine.dispose()


def test_finding_18_bundle_config_names_setting_and_withholds_secrets(tmp_path, monkeypatch):
    host_path = tmp_path / "host-connector.yml"
    host_path.write_text(
        yaml.safe_dump(
            {
                "Secrets": {"Source_type": "ENVIRONMENT"},
                "Orchestration": {"Project": "default"},
                "Engine": {"dev": {"Jdbc_url": "jdbc:sqlite:engine.db", "Schema": "main"}},
            },
            sort_keys=False,
        )
    )
    host = load_config(host_path)

    # Case A: literal bad setting names its exact key path and what was expected.
    bad_literal = tmp_path / "bundle-literal.yml"
    bad_literal.write_text(
        yaml.safe_dump(
            {
                "Secrets": {"Source_type": "ENVIRONMENT"},
                "Orchestration": {"dev": {"Task_timeout_seconds": "not-a-number"}},
            },
            sort_keys=False,
        )
    )
    with pytest.raises(ConfigurationError) as lit_exc:
        project_config(host, bad_literal)
    lit_msg = str(lit_exc.value)
    assert "Task_timeout_seconds" in lit_msg
    assert "rejected project settings (ConfigurationError)" not in lit_msg

    # Case B: resolved secret/env value is withheld while the setting key path stays visible.
    secret_val = "top-secret-warehouse-cred-987654"
    monkeypatch.setenv("BAD_WAREHOUSE_URL", f"bad-scheme://{secret_val}")
    bad_env = tmp_path / "bundle-env.yml"
    bad_env.write_text(
        yaml.safe_dump(
            {
                "Secrets": {"Source_type": "ENVIRONMENT"},
                "Warehouse": {
                    "dev": {
                        "Jdbc_url": "BAD_WAREHOUSE_URL",
                        "Schema": "main",
                        "Auth_mode": "NONE",
                    }
                },
            },
            sort_keys=False,
        )
    )
    with pytest.raises(ConfigurationError) as env_exc:
        project_config(host, bad_env)
    env_msg = str(env_exc.value)
    assert "Warehouse.dev" in env_msg
    assert "JDBC URL" in env_msg
    assert secret_val not in env_msg
    assert "[withheld]" in env_msg
