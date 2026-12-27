"""The connection tests a pipeline run makes before it starts."""

import logging
import socket
import threading
import time
from dataclasses import replace
from pathlib import Path

import pytest

from etl_craft.config import (
    CloningConfig,
    parse_config,
)
from etl_craft.core.errors import ConnectionTestError
from etl_craft.execution import connections
from etl_craft.execution.connections import (
    connection_steps,
    probe_email_relay,
    probe_warehouse,
)
from etl_craft.warehouse.questions import ANSWER_SECONDS, Question
from fixtures.services import POSTGRES_DB, POSTGRES_PASSWORD, POSTGRES_USER, require

SECRET_VAR = "ETL_CRAFT_TEST_WAREHOUSE_SECRET"


@pytest.fixture(autouse=True)
def configured_secret(monkeypatch):
    monkeypatch.setenv(SECRET_VAR, "test-secret")


def config(warehouse_url=None, relay=None):
    raw = {
        "Secrets": {"Source_type": "ENVIRONMENT"},
        "Orchestration": {"Project": "default"},
        "Engine": {"dev": {"Jdbc_url": "jdbc:sqlite:e.db", "Schema": "main"}},
    }
    if warehouse_url is not None:
        raw["Warehouse"] = {
            "dev": {
                "Jdbc_url": warehouse_url,
                "Schema": "main" if warehouse_url.startswith("jdbc:duckdb:") else "public",
                "User": POSTGRES_USER,
                "Auth_mode": "NONE" if warehouse_url.startswith("jdbc:duckdb:") else "PASSWORD",
                "Secret": SECRET_VAR,
            }
        }
    if relay is not None:
        raw["Orchestration"]["Email"] = {
            "Host": relay[0],
            "Port": relay[1],
            "From_address": "e@x.io",
            "Tls_mode": "NONE",
        }
    return parse_config(raw, Path("/tmp/craft-connector.yml"))


def check(config, handlers):
    """Test the connections of pipeline P's run, and wait for the answers."""
    for _ in connection_steps(None, config, "P", handlers):
        time.sleep(0.01)


def closed_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def probes(monkeypatch):
    """Replace both probes with fakes that fail, and record which ran."""
    ran = []

    def warehouse(config, engine_db=None, *, schema=False):
        ran.append("warehouse and schema" if schema else "warehouse")
        return "refused"

    def relay(config):
        ran.append("relay")
        return "timed out"

    monkeypatch.setattr(connections, "probe_warehouse", warehouse)
    monkeypatch.setattr(connections, "probe_email_relay", relay)
    return ran


@pytest.mark.unit
@pytest.mark.parametrize(
    ("handlers", "tested"),
    [
        ({"PYTHON"}, []),
        ({"SQL"}, ["warehouse"]),
        # Alerts send in their own runs, so a run never waits on the relay.
        ({"BUSINESS_RULES", "ALERT"}, ["warehouse"]),
        ({"ALERT"}, []),
    ],
)
def test_only_the_connections_a_run_uses_are_tested(probes, handlers, tested):
    both = config("jdbc:postgresql://127.0.0.1:1/x", ("127.0.0.1", 1))
    if "warehouse" in tested:
        with pytest.raises(ConnectionTestError) as error:
            check(both, handlers)
        assert str(error.value).startswith("P: a connection test failed, so no run was started")
    else:
        check(both, handlers)
    assert probes == tested


@pytest.mark.unit
def test_cloning_needs_the_warehouse_and_a_duckdb_file_is_not_tested(probes, tmp_path):
    cloning = replace(config("jdbc:postgresql://127.0.0.1:1/x"), cloning=CloningConfig(True))
    with pytest.raises(ConnectionTestError, match="warehouse: refused"):
        check(cloning, set())
    assert probes == ["warehouse and schema"]
    probes.clear()
    duckdb = config(f"jdbc:duckdb:{tmp_path / 'w.duckdb'}")
    check(duckdb, {"SQL"})
    # Nothing configured, nothing to test.
    check(config(), {"SQL", "ALERT"})
    assert probes == []


@pytest.mark.unit
def test_a_run_waits_for_a_slow_warehouse_without_holding_up_its_supervisor(monkeypatch):
    """Runs of one warehouse share its test, and each step returns while the answer is out."""
    asked, answer = [], threading.Event()

    def slow(config, engine_db=None, *, schema=False):
        asked.append(schema)
        assert answer.wait(10)

    monkeypatch.setattr(connections, "probe_warehouse", slow)
    monkeypatch.setattr(connections, "PROMPT_SECONDS", 0)
    warehouse = config("jdbc:postgresql://127.0.0.1:1/slow")
    first, second = (connection_steps(None, warehouse, code, {"SQL"}) for code in ("A", "B"))
    assert [next(first), next(second), next(first)] == [0.1, 0.1, 0.1]
    answer.set()
    for steps in first, second:
        deadline = time.monotonic() + 10
        while next(steps, None) is not None:
            assert time.monotonic() < deadline
    assert asked == [False]


@pytest.mark.unit
@pytest.mark.parametrize("starts_tasks", [True, False])
def test_a_silent_warehouse_is_named_once_and_holds_an_admission_up_only_so_long(
    monkeypatch, caplog, starts_tasks
):
    """Whoever starts the run's tasks goes on waiting; a request that only admits it does not."""
    silent = Question("PostgreSQL at 127.0.0.1", asked_at=time.monotonic() - ANSWER_SECONDS)
    monkeypatch.setattr(connections, "ask", lambda *_: silent)
    monkeypatch.setattr(connections, "PROMPT_SECONDS", 0)
    steps = connection_steps(
        None,
        config("jdbc:postgresql://127.0.0.1:1/silent"),
        "SALES",
        {"SQL"},
        starts_tasks=starts_tasks,
    )
    with caplog.at_level(logging.WARNING, "etl_craft.execution.connections"):
        waited = [next(steps, None) for _ in range(3)]
    assert waited == ([0.1] * 3 if starts_tasks else [None] * 3)
    assert [record.getMessage() for record in caplog.records] == [
        "SALES: PostgreSQL at 127.0.0.1 has not answered the connection test for 30 s; the "
        "run's tasks start once it does"
    ]


@pytest.mark.unit
def test_an_answer_that_no_longer_comes_fails_the_test(monkeypatch):
    """The supervisor then asks again, on a connection that may reach the warehouse."""
    silent = Question("PostgreSQL at 127.0.0.1", asked_at=time.monotonic() - 900)
    monkeypatch.setattr(connections, "ask", lambda *_: silent)
    monkeypatch.setattr(connections, "PROMPT_SECONDS", 0)
    silent_warehouse = config("jdbc:postgresql://127.0.0.1:1/silent")
    with pytest.raises(ConnectionTestError) as error:
        next(connection_steps(None, silent_warehouse, "P", {"SQL"}))
    assert str(error.value) == (
        "P: a connection test failed, so no run was started — warehouse: PostgreSQL at 127.0.0.1 "
        "has not answered within 900 s; check the warehouse server"
    )


@pytest.mark.unit
def test_the_probes_report_what_failed(monkeypatch):
    port = closed_port()
    assert probe_email_relay(config(relay=("127.0.0.1", port))).startswith(f"127.0.0.1:{port}: ")
    assert probe_email_relay(config()) is None
    unreachable = config(f"jdbc:postgresql://127.0.0.1:{port}/x")
    assert "connection" in probe_warehouse(unreachable).lower()


@pytest.mark.connections
def test_the_probes_reach_live_services(monkeypatch):
    mailpit = require("mailpit_smtp")
    assert probe_email_relay(config(relay=(mailpit.host, mailpit.port))) is None
    pg = require("postgres")
    monkeypatch.setenv(SECRET_VAR, POSTGRES_PASSWORD)
    live = config(f"jdbc:postgresql://{pg.address}/{POSTGRES_DB}")
    assert probe_warehouse(live) is None
