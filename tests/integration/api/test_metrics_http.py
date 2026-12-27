"""Both listeners delegate unsigned exposition and copy the operation's response."""

import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace

import httpx2 as httpx
from fastapi.testclient import TestClient

from etl_craft.api import app
from etl_craft.controller import health
from etl_craft.core.actor import SYSTEM_ACTOR
from etl_craft.engine.metrics import install
from etl_craft.services.operations import OperationContext
from etl_craft.services.operations.metrics import CONTENT_TYPE, Exposition


@contextmanager
def listening(ctx, monkeypatch):
    """Serve the controller's own listener around a loop that only waits; yield its address."""
    started, stop = threading.Event(), threading.Event()
    ports = []
    bind = health.bind_api_address

    def address(host, port):
        listener = bind(host, port)
        ports.append(listener.getsockname()[1])
        return listener

    def supervise(*args):
        started.set()
        assert stop.wait(timeout=10)

    monkeypatch.setattr(health, "bind_api_address", address)
    monkeypatch.setattr(health, "serve", supervise)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(health.serve_health, ctx, stop)
        try:
            assert started.wait(timeout=10)
            yield f"http://127.0.0.1:{ports[0]}"
        finally:
            stop.set()
            future.result(timeout=10)


def test_both_listeners_report_a_controller_loop_that_stands_still(engine_db, monkeypatch):
    """A supervisor that restarts on /health/live replaces a controller that hangs."""
    ctx = OperationContext(
        engine_db.engine, replace(engine_db.config, api_address="127.0.0.1:0"), SYSTEM_ACTOR
    )
    client = TestClient(app.create_app(ctx))
    with listening(ctx, monkeypatch) as url:
        loop = install(ctx.engine)

        def answers(path):
            native = httpx.get(url + path, timeout=5)
            served = client.get(path)
            assert (native.status_code, native.json()) == (served.status_code, served.json())
            return native.status_code, native.json().get("message", "")

        # A process without a loop, such as a UI copy, is alive while it answers.
        assert answers("/health/live")[0] == 200
        loop.progress = time.monotonic()
        assert answers("/health/live")[0] == 200
        # The controller may also wait out an Engine DB outage, 120 s by default.
        loop.progress = time.monotonic() - 400
        assert answers("/health/live")[0] == 200
        loop.progress = time.monotonic() - 421
        for path in ("/health/live", "/health"):
            status, message = answers(path)
            assert status == 503
            assert re.fullmatch(
                r"the controller has stood still for 42\d s, expected at most 420; read its last "
                r"log lines, then restart it",
                message,
            )
        assert client.get("/health/ready").status_code == 200


def test_both_listeners_copy_the_same_unsigned_service_document(engine_db, monkeypatch):
    ctx = OperationContext(
        engine_db.engine, replace(engine_db.config, api_address="127.0.0.1:0"), SYSTEM_ACTOR
    )
    document = Exposition(
        "# HELP etl_craft_example A sample.\n# TYPE etl_craft_example gauge\netl_craft_example 1\n"
    )
    seen = []

    def operation(selected):
        seen.append(selected.engine)
        return document

    monkeypatch.setattr(app, "scrape", operation)
    monkeypatch.setattr(health, "scrape", operation)
    with listening(ctx, monkeypatch) as url:
        native = httpx.get(url + "/metrics", timeout=5)
        assert native.headers["Content-Type"] == CONTENT_TYPE
        client = TestClient(app.create_app(ctx))
        response = client.get("/metrics", headers={"Authorization": "Bearer invalid"})
        assert response.status_code == 200
        assert response.headers["content-type"] == CONTENT_TYPE
        assert response.text == native.text == document.body
        assert client.get("/api/v1/health").status_code == 401
        assert "access-control-allow-origin" not in response.headers
        assert len(seen) == 2
