"""Real warehouse network and timeout failures: DNS, refused port, and statement timeout."""

from __future__ import annotations

import socket
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from sqlalchemy import text

from etl_craft.config import load_config
from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.enums import FailureClass, RetryOn, RunStatus
from etl_craft.engine import transitions
from etl_craft.engine.connection import build_engine
from etl_craft.engine.schema import init_db
from etl_craft.execution.runner import run_task
from fixtures.metadata import add_pipeline, add_task, start_run
from fixtures.services import POSTGRES_DB, POSTGRES_PASSWORD, POSTGRES_USER, require


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _write_project(
    tmp_path: Path,
    *,
    profile_name: str,
    jdbc_url: str,
    schema: str,
    user: str = "",
    password_env: str = "",
    table_format: str = "NATIVE",
    warehouse_name: str | None = None,
) -> Path:
    db_path = tmp_path / "engine.db"
    wh: dict[str, object] = {
        "Jdbc_url": jdbc_url,
        "Schema": schema,
        "Auth_mode": "PASSWORD" if password_env else "NONE",
    }
    if user:
        wh["User"] = user
    if password_env:
        wh["Secret"] = password_env
    warehouse_section: dict[str, object] = {
        "Table_format": table_format,
        profile_name: wh,
    }
    if warehouse_name:
        warehouse_section["Name"] = warehouse_name
    raw = {
        "Secrets": {"Source_type": "ENVIRONMENT"},
        "Orchestration": {"Project": "default", "Task_timeout_seconds": 30},
        "Engine": {
            profile_name: {
                "Jdbc_url": f"jdbc:sqlite:///{db_path}",
                "Schema": "main",
                "Auth_mode": "NONE",
            }
        },
        "Warehouse": warehouse_section,
    }
    path = tmp_path / "craft-connector.yml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path


def _run_one_sql(
    config_path: Path,
    profile_name: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    select_query: str = "SELECT 1 AS id",
    task_timeout: int | None = None,
):
    monkeypatch.setenv("ETL_CRAFT_PROFILE", profile_name)
    config = load_config(config_path)
    eng = build_engine(config)
    try:
        with acting_as(SYSTEM_ACTOR):
            init_db(eng)
        with acting_as(SYSTEM_ACTOR), eng.begin() as conn:
            pid = add_pipeline(conn, "P")
            params: dict[str, str] = {
                "SQL_ACTION": "CREATE_TABLE",
                "TARGET_OBJECT": f"{config.warehouse.schema}.out_t",
                "SELECT_QUERY": select_query,
                "RETRIES": "0",
                "RETRY_ON": str(RetryOn.TRANSIENT),
            }
            if task_timeout is not None:
                params["TASK_TIMEOUT_SECONDS"] = str(task_timeout)
            tid = add_task(conn, pid, "probe", "SQL", **params)
            run_id = start_run(conn, pid)
            tr_id = transitions.find_or_create_task_run(conn, tid, run_id).task_run_id
            transitions.queue_attempt(
                conn, tr_id, SYSTEM_ACTOR, not_before=datetime(2000, 1, 1, tzinfo=UTC)
            )
        with acting_as(SYSTEM_ACTOR):
            outcome = run_task(eng, config, "P", "probe")
        with eng.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT STATUS AS status, FAILURE_CLASS AS failure_class, "
                    "(RETRYABLE_FLAG='Y') AS retryable, ERROR_MESSAGE AS error_message "
                    "FROM AUD_TASK_ATTEMPTS ORDER BY ATTEMPT_ID DESC LIMIT 1"
                )
            ).one()
        return outcome, row
    finally:
        eng.dispose()


@pytest.mark.warehouse_postgres
@pytest.mark.parametrize(
    ("case", "profile_name", "host"),
    [
        ("dns", "pg_dns", "no-such-pg-warehouse.invalid"),
        ("refused", "pg_refused", "127.0.0.1"),
    ],
)
def test_postgres_warehouse_dns_and_refused_port_name_profile_and_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str, profile_name: str, host: str
):
    secret = "wh-super-secret-pg-99"
    monkeypatch.setenv("PG_WH_SECRET", secret)
    port = 5432 if case == "dns" else _unused_port()
    path = _write_project(
        tmp_path,
        profile_name=profile_name,
        jdbc_url=f"jdbc:postgresql://{host}:{port}/etl_craft?connect_timeout=2",
        schema="public",
        user="etl_craft",
        password_env="PG_WH_SECRET",
    )
    outcome, row = _run_one_sql(path, profile_name, monkeypatch)
    assert outcome.status == RunStatus.FAILED
    assert row.failure_class == FailureClass.TRANSIENT
    assert profile_name in outcome.message
    assert host in outcome.message
    assert secret not in outcome.message
    assert secret not in (row.error_message or "")


@pytest.mark.warehouse_postgres
def test_postgres_warehouse_statement_timeout_names_profile_and_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    pg = require("postgres")
    secret = POSTGRES_PASSWORD
    monkeypatch.setenv("PG_WH_TIMEOUT_SECRET", secret)
    profile_name = "pg_timeout"
    path = _write_project(
        tmp_path,
        profile_name=profile_name,
        jdbc_url=(
            f"jdbc:postgresql://{pg.host}:{pg.port}/{POSTGRES_DB}"
            "?options=-c%20statement_timeout%3D200"
        ),
        schema="public",
        user=POSTGRES_USER,
        password_env="PG_WH_TIMEOUT_SECRET",
    )
    outcome, row = _run_one_sql(
        path, profile_name, monkeypatch, select_query="SELECT pg_sleep(5)::text AS id"
    )
    assert outcome.status == RunStatus.FAILED
    assert row.failure_class in {FailureClass.TRANSIENT, FailureClass.PERMANENT}
    assert profile_name in outcome.message
    assert pg.host in outcome.message
    assert "statement timeout" in outcome.message.lower()


@pytest.mark.warehouse_trino_iceberg
def test_trino_warehouse_dns_refused_and_timeout_name_profile_and_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # 1. DNS failure
    dns_host = "no-such-trino-warehouse.invalid"
    (tmp_path / "dns").mkdir(exist_ok=True)
    dns_path = _write_project(
        tmp_path / "dns",
        profile_name="trino_dns",
        jdbc_url=f"jdbc:trino://{dns_host}:8080/iceberg/s",
        schema="s",
        user="etl",
        table_format="ICEBERG",
    )
    outcome, row = _run_one_sql(dns_path, "trino_dns", monkeypatch)
    assert outcome.status == RunStatus.FAILED
    assert row.failure_class == FailureClass.TRANSIENT
    assert "trino_dns" in outcome.message
    assert dns_host in outcome.message

    # 2. Refused port
    (tmp_path / "refused").mkdir(exist_ok=True)
    port = _unused_port()
    refused_path = _write_project(
        tmp_path / "refused",
        profile_name="trino_refused",
        jdbc_url=f"jdbc:trino://127.0.0.1:{port}/iceberg/s",
        schema="s",
        user="etl",
        table_format="ICEBERG",
    )
    outcome, row = _run_one_sql(refused_path, "trino_refused", monkeypatch)
    assert outcome.status == RunStatus.FAILED
    assert row.failure_class == FailureClass.TRANSIENT
    assert "trino_refused" in outcome.message
    assert "127.0.0.1" in outcome.message

    # 3. Query timeout on real Trino service
    import trino as trino_driver

    trino = require("trino")
    schema = f"net_timeout_{uuid4().hex[:8]}"
    with trino_driver.dbapi.connect(
        host=trino.host, port=trino.port, user="etl", catalog="iceberg"
    ) as setup_conn:
        cur = setup_conn.cursor()
        cur.execute(f"CREATE SCHEMA IF NOT EXISTS iceberg.{schema}")
        cur.fetchall()
    (tmp_path / "timeout").mkdir(exist_ok=True)
    timeout_path = _write_project(
        tmp_path / "timeout",
        profile_name="trino_timeout",
        jdbc_url=(
            f"jdbc:trino://{trino.host}:{trino.port}/iceberg/{schema}"
            "?session_properties=%7B%22query_max_execution_time%22%3A%22100ms%22%7D"
        ),
        schema=schema,
        user="etl",
        table_format="ICEBERG",
    )
    outcome, row = _run_one_sql(
        timeout_path,
        "trino_timeout",
        monkeypatch,
        select_query=(
            "SELECT count(*) AS id FROM UNNEST(sequence(1, 5000)) a(x) "
            "CROSS JOIN UNNEST(sequence(1, 5000)) b(y) "
            "CROSS JOIN UNNEST(sequence(1, 5000)) c(z)"
        ),
    )
    assert outcome.status == RunStatus.FAILED
    assert row.failure_class == FailureClass.TRANSIENT
    assert "trino_timeout" in outcome.message
    assert trino.host in outcome.message


@pytest.mark.warehouse_duckdb
def test_duckdb_warehouse_task_timeout_names_task_and_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    wh_file = tmp_path / "wh.duckdb"
    path = _write_project(
        tmp_path,
        profile_name="duck_timeout",
        jdbc_url=f"jdbc:duckdb:{wh_file}",
        schema="main",
        warehouse_name="DuckDB",
    )
    outcome, row = _run_one_sql(
        path,
        "duck_timeout",
        monkeypatch,
        select_query=(
            "SELECT count(*) AS id FROM range(1, 200000) a CROSS JOIN range(1, 200000) b "
            "WHERE (a.range * b.range) % 97 = 1"
        ),
        task_timeout=1,
    )
    assert outcome.status == RunStatus.FAILED
    assert row.failure_class == FailureClass.TRANSIENT
    assert "timed out" in outcome.message.lower()
