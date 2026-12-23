"""Unmanaged SQL_SCRIPT writes to managed targets are refused at validate, deploy, and run."""

from __future__ import annotations

import logging

import pytest
import yaml
from sqlalchemy import text

from etl_craft.config import load_config
from etl_craft.core.actor import current_actor
from etl_craft.core.enums import ActionName, ApiRole, Handler, RunStatus, SqlAction
from etl_craft.execution.pipeline import run_pipeline
from etl_craft.services.operations.context import OperationContext
from etl_craft.warehouse.connection import build_warehouse_engine
from fixtures.actions import act
from fixtures.metadata import add_pipeline, add_task


def _project_config(engine_db, tmp_path):
    (tmp_path / "sql_scripts").mkdir(exist_ok=True)
    warehouse_path = tmp_path / "warehouse.duckdb"
    profile = engine_db.config.engine
    schema = "public" if profile.jdbc_url.startswith("jdbc:postgresql") else "main"
    engine_block: dict[str, object] = {"Jdbc_url": profile.jdbc_url, "Schema": schema}
    if profile.auth_mode != "NONE":
        engine_block |= {
            "User": profile.user,
            "Auth_mode": str(profile.auth_mode),
            "Secret": profile.secret_var,
        }
    raw = {
        "Secrets": {"Source_type": "ENVIRONMENT"},
        "Orchestration": {"Project": "default"},
        "Engine": {"dev": engine_block},
        "Warehouse": {
            "dev": {
                "Jdbc_url": f"jdbc:duckdb:{warehouse_path}",
                "Schema": "main",
            }
        },
    }
    config_path = tmp_path / "craft-connector.yml"
    config_path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return load_config(config_path)


@pytest.mark.parametrize(
    "sql_body",
    [
        "INSERT INTO main.orders (id) VALUES (99)",
        "UPDATE main.orders SET id = 99 WHERE id = 1",
        "DELETE FROM main.orders WHERE id = 1",
        (
            "MERGE INTO main.orders t USING (SELECT 1 AS id) s ON t.id = s.id "
            "WHEN MATCHED THEN UPDATE SET id = 99"
        ),
    ],
    ids=["insert", "update", "delete", "merge"],
)
def test_validate_and_run_refuse_sql_script_writing_managed_target(
    engine_db, tmp_path, sql_body, caplog
):
    config = _project_config(engine_db, tmp_path)
    (tmp_path / "sql_scripts" / "override.sql").write_text(f"{sql_body};\n", encoding="utf-8")

    with engine_db.engine.begin() as conn:
        managed_pipe = add_pipeline(conn, "MANAGED")
        add_task(
            conn,
            managed_pipe,
            "load_orders",
            Handler.SQL,
            SQL_ACTION=SqlAction.CREATE_TABLE,
            TARGET_OBJECT="main.orders",
            SELECT_QUERY="SELECT 1 AS id",
        )
        script_pipe = add_pipeline(conn, "SCRIPT")
        add_task(
            conn,
            script_pipe,
            "override_orders",
            Handler.SQL_SCRIPT,
            SCRIPT_FILE="sql_scripts/override.sql",
        )

    # Seed managed target so run-time refusal proves nothing executed against it.
    wh = build_warehouse_engine(config)
    try:
        with wh.begin() as conn:
            conn.execute(text("CREATE TABLE main.orders (id BIGINT)"))
            conn.execute(text("INSERT INTO main.orders VALUES (1)"))
    finally:
        wh.dispose()

    ctx = OperationContext(engine_db.engine, config, current_actor(), role=ApiRole.ADMIN)
    report = act(ctx, ActionName.VALIDATE)
    assert report.failed
    failures = [f.message for f in report.findings if f.status == "FAIL"]
    assert failures
    message = failures[0]
    assert "sql_scripts/override.sql" in message
    assert "statement 1" in message
    assert "main.orders" in message
    assert "MANAGED.load_orders" in message
    assert "SQL_ACTION=CREATE_TABLE" in message
    assert "managed SQL actions" in message

    deployed = act(ctx, ActionName.DEPLOY)
    assert deployed.failed
    deploy_failures = [f.message for reparse in deployed.reparses for f in reparse.findings]
    assert any(
        "MANAGED.load_orders" in msg and "sql_scripts/override.sql" in msg
        for msg in deploy_failures
    )

    with caplog.at_level(logging.INFO, logger="etl_craft.handlers.sql_script"):
        outcome = run_pipeline(engine_db.engine, config, "SCRIPT")
    assert outcome.status == RunStatus.FAILED
    # Statement audit must show nothing executed for the refused script.
    assert not any("statement 1 starting" in rec.getMessage() for rec in caplog.records)
    with engine_db.engine.connect() as conn:
        err_msg = conn.execute(
            text("SELECT ERROR_MESSAGE FROM AUD_TASK_ATTEMPTS ORDER BY ATTEMPT_ID DESC LIMIT 1")
        ).scalar_one()
    assert "sql_scripts/override.sql" in (err_msg or "")
    assert "MANAGED.load_orders" in (err_msg or "")
    assert "SQL_ACTION=CREATE_TABLE" in (err_msg or "")

    wh = build_warehouse_engine(config)
    try:
        with wh.connect() as conn:
            assert conn.execute(text("SELECT id FROM main.orders")).all() == [(1,)]
    finally:
        wh.dispose()


def test_maintenance_and_grant_statements_and_unmanaged_writes_pass(engine_db, tmp_path):
    config = _project_config(engine_db, tmp_path)
    (tmp_path / "sql_scripts" / "maintain.sql").write_text(
        "VACUUM main.orders;\n"
        "ANALYZE main.orders;\n"
        "OPTIMIZE main.orders;\n"
        "GRANT SELECT ON main.orders TO analytics_reader;\n"
        "ALTER TABLE main.orders EXECUTE optimize;\n",
        encoding="utf-8",
    )
    (tmp_path / "sql_scripts" / "unmanaged.sql").write_text(
        "CREATE TABLE IF NOT EXISTS main.scratch_notes (id BIGINT);\n"
        "INSERT INTO main.scratch_notes VALUES (7);\n",
        encoding="utf-8",
    )

    with engine_db.engine.begin() as conn:
        managed_pipe = add_pipeline(conn, "MANAGED")
        add_task(
            conn,
            managed_pipe,
            "load_orders",
            Handler.SQL,
            SQL_ACTION=SqlAction.CREATE_TABLE,
            TARGET_OBJECT="main.orders",
            SELECT_QUERY="SELECT 1 AS id",
        )
        maint_pipe = add_pipeline(conn, "MAINT")
        add_task(
            conn,
            maint_pipe,
            "maintain_orders",
            Handler.SQL_SCRIPT,
            SCRIPT_FILE="sql_scripts/maintain.sql",
        )
        unmanaged_pipe = add_pipeline(conn, "UNMANAGED")
        add_task(
            conn,
            unmanaged_pipe,
            "write_notes",
            Handler.SQL_SCRIPT,
            SCRIPT_FILE="sql_scripts/unmanaged.sql",
        )

    ctx = OperationContext(engine_db.engine, config, current_actor(), role=ApiRole.ADMIN)
    report = act(ctx, ActionName.VALIDATE)
    assert not report.failed, [f.message for f in report.findings]

    outcome = run_pipeline(engine_db.engine, config, "UNMANAGED")
    assert outcome.status == RunStatus.SUCCESS
    wh = build_warehouse_engine(config)
    try:
        with wh.connect() as conn:
            assert conn.execute(text("SELECT id FROM main.scratch_notes")).all() == [(7,)]
    finally:
        wh.dispose()
