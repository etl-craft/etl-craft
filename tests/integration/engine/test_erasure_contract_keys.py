"""Erasure on protected targets reads the published SCD merge contract and refuses ambiguity."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from sqlalchemy import text

from etl_craft.config import ConnectionProfile
from etl_craft.core.actor import current_actor
from etl_craft.core.enums import ActionName, ActionOutcome, ApiRole, AuthMode, SqlAction
from etl_craft.core.enums_protection import ProtectionKind, ProtectionStatus
from etl_craft.core.errors import SqlGuardError
from etl_craft.core.protection import ProtectionEvent, ProtectionReport
from etl_craft.engine.privacy import guarded
from etl_craft.engine.protection_events import append, target_identity
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.services.operations.actions import invoke
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.erasure import EraseInput
from etl_craft.warehouse.connection import build_warehouse_engine
from fixtures.metadata import add_pipeline, add_task


def _setup_protected_target(engine_db, tmp_path, monkeypatch):
    monkeypatch.setenv("ERASURE_HMAC", "test-hmac-secret")
    warehouse_path = tmp_path / "warehouse.duckdb"
    profile = ConnectionProfile(
        section="Warehouse",
        name="test",
        jdbc_url=f"jdbc:duckdb:{warehouse_path}",
        schema="main",
        user="",
        auth_mode=AuthMode.NONE,
    )
    config = replace(engine_db.config, warehouse=profile, privacy_hmac_secret="ERASURE_HMAC")
    warehouse = build_warehouse_engine(config)
    try:
        with warehouse.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE main.protected ("
                    "id BIGINT, account_id BIGINT, name VARCHAR, ec_row_id BIGINT, "
                    "EC_PROTECTION VARCHAR, EC_ROW_FINGERPRINT VARCHAR, "
                    "EC_PROTECTION_REQUEST_ID VARCHAR)"
                )
            )
            # Row has protection state without an embedded contract key, proving erasure
            # reads the published Engine DB contract rather than scanning/falling back.
            payload = json.dumps({"format": 1, "revision": 1, "locks": {}, "values": {}})
            conn.execute(
                text(
                    "INSERT INTO main.protected "
                    "(id, account_id, name, ec_row_id, EC_PROTECTION) VALUES "
                    "(1, 10, 'Alice', 1, :payload), (2, 20, 'Bob', 2, :payload)"
                ),
                {"payload": payload},
            )
    finally:
        warehouse.dispose()
    canonical, physical = target_identity(config, "warehouse.main.protected")
    with selected_project(1), guarded(config), engine_db.engine.begin() as conn:
        req_id = append(
            conn,
            canonical,
            ProtectionReport(
                request_id=None,
                status=ProtectionStatus.PENDING,
                events=(ProtectionEvent(ProtectionKind.LOCK, "a" * 32, ("id",), ("b" * 32,)),),
            ),
            None,
            physical,
            privacy_key="test-hmac-secret",
        )
        append(
            conn,
            canonical,
            ProtectionReport(request_id=req_id, status=ProtectionStatus.COMMITTED),
            None,
            physical,
            privacy_key="test-hmac-secret",
        )
    ctx = OperationContext(engine_db.engine, config, current_actor(), role=ApiRole.ADMIN)
    return ctx, config, "warehouse.main.protected"


def test_erasure_uses_published_contract_key_even_when_erased_column_differs(
    engine_db, tmp_path, monkeypatch
):
    ctx, config, target = _setup_protected_target(engine_db, tmp_path, monkeypatch)
    with engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        add_task(
            conn,
            pipeline,
            "merge_protected",
            "SQL",
            SQL_ACTION=SqlAction.SCD2_MERGE,
            TARGET_OBJECT="main.protected",
            SELECT_QUERY="SELECT 1 AS id, 10 AS account_id, 'Alice' AS name",
            MERGE_KEY="id",
            MERGE_COMPARE_COLUMNS="name",
        )

    report = invoke(
        ctx,
        ActionName.ERASE,
        EraseInput(table=target, column="name", value="Alice", reason="gdpr-request"),
    )
    assert sum(t.rows for t in report.tables) == 1

    warehouse = build_warehouse_engine(config)
    try:
        with warehouse.connect() as conn:
            remaining = conn.execute(text("SELECT name FROM main.protected")).scalars().all()
        assert remaining == ["Bob"]
    finally:
        warehouse.dispose()

    with engine_db.engine.connect() as conn:
        event_cols = [
            json.loads(row)
            for row in conn.execute(
                text(
                    "SELECT COLUMN_NAMES FROM AUD_PROTECTION_EVENTS "
                    "WHERE EVENT_TYPE='ERASURE' AND STATUS='PENDING'"
                )
            ).scalars()
        ]
        committed_erasure = conn.execute(
            text(
                "SELECT COUNT(*) FROM AUD_PROTECTION_EVENTS "
                "WHERE EVENT_TYPE='ERASURE' AND STATUS='COMMITTED'"
            )
        ).scalar_one()
        subjects = conn.execute(
            text("SELECT ACTIVE_FLAG AS active_flag FROM AUD_ERASURE_SUBJECTS")
        ).all()
        actions = conn.execute(
            text(
                "SELECT OUTCOME AS outcome, EXIT_CODE AS exit_code FROM AUD_ACTIONS "
                "WHERE COMMAND=:action ORDER BY ACTION_ID DESC LIMIT 1"
            ),
            {"action": ActionName.ERASE},
        ).one()
    assert ["id"] in event_cols
    assert committed_erasure >= 1
    assert len(subjects) == 1 and subjects[0].active_flag == "Y"
    assert actions.outcome == ActionOutcome.SUCCESS
    assert actions.exit_code == 0


def test_erasure_fails_without_deleting_when_protected_target_has_no_contract(
    engine_db, tmp_path, monkeypatch
):
    ctx, config, target = _setup_protected_target(engine_db, tmp_path, monkeypatch)
    with engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        # Managed ingestion target with EC_PROTECTION column, but no SCD merge contract.
        add_task(
            conn,
            pipeline,
            "ingest_protected",
            "PYTHON",
            SCRIPT_KIND="INGESTION",
            TARGET_OBJECT="main.protected",
            SCRIPT_FILE="python_scripts/ingest.py",
        )

    with pytest.raises(SqlGuardError) as exc_info:
        invoke(
            ctx,
            ActionName.ERASE,
            EraseInput(table=target, column="name", value="Alice", reason="gdpr-request"),
        )
    message = str(exc_info.value)
    assert "protected" in message
    assert "no published SCD merge contract" in message
    assert "MERGE_KEY" in message
    assert "deploy" in message.lower()

    warehouse = build_warehouse_engine(config)
    try:
        with warehouse.connect() as conn:
            remaining = sorted(
                conn.execute(text("SELECT name FROM main.protected")).scalars().all()
            )
        assert remaining == ["Alice", "Bob"]
    finally:
        warehouse.dispose()

    with engine_db.engine.connect() as conn:
        subjects = conn.execute(
            text("SELECT ACTIVE_FLAG AS active_flag FROM AUD_ERASURE_SUBJECTS")
        ).all()
        action = conn.execute(
            text(
                "SELECT OUTCOME AS outcome, EXIT_CODE AS exit_code FROM AUD_ACTIONS "
                "WHERE COMMAND=:action ORDER BY ACTION_ID DESC LIMIT 1"
            ),
            {"action": ActionName.ERASE},
        ).one()
    assert len(subjects) == 1 and subjects[0].active_flag == "Y"
    assert action.outcome == ActionOutcome.FAILURE
    assert action.exit_code == SqlGuardError.exit_code


def test_erasure_fails_without_deleting_when_protected_target_has_conflicting_contracts(
    engine_db, tmp_path, monkeypatch
):
    ctx, config, target = _setup_protected_target(engine_db, tmp_path, monkeypatch)
    with engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        add_task(
            conn,
            pipeline,
            "merge_by_id",
            "SQL",
            SQL_ACTION=SqlAction.SCD2_MERGE,
            TARGET_OBJECT="main.protected",
            SELECT_QUERY="SELECT 1 AS id, 10 AS account_id, 'Alice' AS name",
            MERGE_KEY="id",
            MERGE_COMPARE_COLUMNS="name",
        )
        add_task(
            conn,
            pipeline,
            "merge_by_account",
            "SQL",
            SQL_ACTION=SqlAction.SCD2_MERGE,
            TARGET_OBJECT="main.protected",
            SELECT_QUERY="SELECT 1 AS id, 10 AS account_id, 'Alice' AS name",
            MERGE_KEY="account_id",
            MERGE_COMPARE_COLUMNS="name",
        )

    with pytest.raises(SqlGuardError) as exc_info:
        invoke(
            ctx,
            ActionName.ERASE,
            EraseInput(table=target, column="name", value="Alice", reason="gdpr-request"),
        )
    message = str(exc_info.value)
    assert "protected" in message
    assert "ambiguous" in message.lower()
    assert "account_id" in message and "id" in message
    assert "resolve" in message.lower()

    warehouse = build_warehouse_engine(config)
    try:
        with warehouse.connect() as conn:
            remaining = sorted(
                conn.execute(text("SELECT name FROM main.protected")).scalars().all()
            )
        assert remaining == ["Alice", "Bob"]
    finally:
        warehouse.dispose()

    with engine_db.engine.connect() as conn:
        subjects = conn.execute(
            text("SELECT ACTIVE_FLAG AS active_flag FROM AUD_ERASURE_SUBJECTS")
        ).all()
        action = conn.execute(
            text(
                "SELECT OUTCOME AS outcome, EXIT_CODE AS exit_code FROM AUD_ACTIONS "
                "WHERE COMMAND=:action ORDER BY ACTION_ID DESC LIMIT 1"
            ),
            {"action": ActionName.ERASE},
        ).one()
    assert len(subjects) == 1 and subjects[0].active_flag == "Y"
    assert action.outcome == ActionOutcome.FAILURE
    assert action.exit_code == SqlGuardError.exit_code
