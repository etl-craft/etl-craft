"""Unsigned readiness reports safe causes without publishing database exception details."""

import threading
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError

from etl_craft.api.app import create_app
from etl_craft.api.gateway import Gateway
from etl_craft.core.actor import SYSTEM_ACTOR
from etl_craft.core.errors import ConfigurationError, MigrationError
from etl_craft.services.operations import OperationContext, processes

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("kind", [OperationalError, MigrationError, ConfigurationError])
def test_readiness_keeps_exception_details_out_of_responses_and_logs(monkeypatch, caplog, kind):
    secret = "private-db-password"
    detail = f"/private/project/config.yml internal-db.example {secret}"
    error = (
        OperationalError(
            "SELECT private_column FROM private_table", {"password": secret}, Exception(detail)
        )
        if kind is OperationalError
        else kind(detail)
    )
    outcome = [error]

    def check_schema(ctx, connection, *, package_only):
        if outcome:
            raise outcome[0]

    setup_probe(monkeypatch, check_schema)
    ctx = OperationContext(
        create_engine("sqlite://"), SimpleNamespace(docs_site=None), SYSTEM_ACTOR
    )
    with TestClient(create_app(ctx, gateway=Gateway(threading.Event()))) as client:
        response = client.get("/health")
        assert response.status_code == 503
        assert "not ready" in response.text
        assert ("package version" in response.text) == (kind is MigrationError)
        for private in (
            secret,
            "/private/project",
            "internal-db.example",
            "SELECT",
            "private_table",
        ):
            assert private not in response.text
            assert private not in caplog.text
        assert kind.__name__ in caplog.text
        assert response.json()["message"] in caplog.text
        outcome.clear()
        assert client.get("/health").status_code == 200


def setup_probe(monkeypatch, check_schema):
    monkeypatch.setattr(
        processes,
        "for_engine",
        lambda _: SimpleNamespace(session_connection=lambda *_: nullcontext()),
    )
    monkeypatch.setattr(processes, "check_package_schema", check_schema)


def test_overlapping_readiness_shares_one_check_while_liveness_answers(monkeypatch):
    checking = threading.Event()
    joined = threading.Event()
    release = threading.Event()

    class ObservedFuture(Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout)

    def check_schema(ctx, connection, *, package_only):
        assert not checking.is_set(), "a second probe opened its own schema check"
        checking.set()
        assert release.wait(5)

    setup_probe(monkeypatch, check_schema)
    monkeypatch.setattr(processes, "Future", ObservedFuture)
    ctx = OperationContext(
        create_engine("sqlite://"), SimpleNamespace(docs_site=None), SYSTEM_ACTOR
    )
    app = create_app(ctx, gateway=Gateway(threading.Event()))
    with TestClient(app) as client, ThreadPoolExecutor(2) as requests:
        try:
            first = requests.submit(client.get, "/health/ready")
            assert checking.wait(5)
            second = requests.submit(client.get, "/health")
            assert joined.wait(5)
            assert client.get("/health/live").status_code == 200
        finally:
            release.set()
        responses = [first.result(timeout=5), second.result(timeout=5)]
    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
