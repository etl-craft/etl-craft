"""The exact Python files included in the guide run against a DuckDB warehouse."""

import importlib.util
import json
import logging
from dataclasses import replace
from pathlib import Path

import pytest
from sqlalchemy import text

from etl_craft.config import parse_config
from etl_craft.scripting import ScriptTask

pytestmark = pytest.mark.docs
ROOT = Path(__file__).resolve().parents[3]


def test_python_contract_examples(tmp_path):
    config = parse_config(
        {
            "Secrets": {"Source_type": "ENVIRONMENT"},
            "Orchestration": {"Project": "default"},
            "Engine": {"dev": {"Jdbc_url": "jdbc:sqlite:engine.db", "Schema": "main"}},
            "Warehouse": {
                "dev": {
                    "Jdbc_url": f"jdbc:duckdb:{tmp_path / 'warehouse.duckdb'}",
                    "Schema": "main",
                }
            },
        },
        tmp_path / "craft-connector.yml",
    )
    task = ScriptTask(
        pipeline_code="EXAMPLE",
        task_code="load",
        pipeline_run_id=2,
        pipeline_id=1,
        task_run_id=3,
        refresh_type="INCREMENTAL",
        offset=None,
        input_params={},
        task_params={},
        force=False,
        config=config,
        logger=logging.getLogger("example"),
    )
    with task.warehouse() as engine, engine.begin() as conn:
        conn.execute(
            text(
                "CREATE TABLE main.orders (id INTEGER PRIMARY KEY, amount INTEGER, "
                "ec_pipeline_id BIGINT, ec_pipeline_run_id BIGINT, ec_task_run_id BIGINT)"
            )
        )
    (tmp_path / "orders.json").write_text(
        json.dumps([{"id": 1, "amount": 7}, {"id": 2, "amount": 9}])
    )
    scripts = {}
    guide = (ROOT / "docs/guides/python-scripts.md").read_text()
    for name in ("contract_ingestion", "contract_warehouse"):
        relative = f"docs/examples/python_scripts/{name}.py"
        assert f'--8<-- "{relative}"' in guide
        spec = importlib.util.spec_from_file_location(name, ROOT / relative)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        scripts[name] = module.run
    result = scripts["contract_ingestion"](task)
    assert result.row_count == 2
    assert result.offset.value == 2
    # A replay after warehouse commit but before Engine success must not double rows.
    scripts["contract_ingestion"](task)
    empty = scripts["contract_ingestion"](replace(task, offset=result.offset))
    assert empty.row_count == 0
    assert empty.offset is None
    summary = scripts["contract_warehouse"](replace(task, task_code="summary", offset=None))
    assert summary.variables == {"orders": 2, "amount": 16}
    assert summary.row_count is None
    assert summary.offset is None
    with task.warehouse() as engine, engine.connect() as conn:
        rows = conn.execute(text("SELECT * FROM main.orders ORDER BY id")).mappings().all()
    assert all(
        (row["ec_pipeline_id"], row["ec_pipeline_run_id"], row["ec_task_run_id"]) == (1, 2, 3)
        for row in rows
    )


def test_external_sync_example_follows_resumes_and_fails_with_the_tool(
    tmp_path, monkeypatch, caplog
):
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from etl_craft.scripting import PermanentError, TransientError

    tool = {"running": [], "polls": 0, "final": "succeeded", "started": 0, "error": None}
    log = ["extracting orders", "loaded 42 rows"]

    class Tool(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, body):
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            assert self.headers["Authorization"] == "Bearer secret-token"
            tool["started"] += 1
            self.reply({"id": 7, "status": "pending"})

        def do_GET(self):
            if tool["error"]:
                self.send_error(tool["error"])
                return
            path, _, query = self.path.partition("?")
            if path.endswith("/jobs"):
                self.reply({"jobs": tool["running"]})
            elif path.endswith("/logs"):
                offset = int(query.split("=")[1])
                shown = log[: tool["polls"]]
                self.reply({"lines": shown[offset:]})
            else:
                tool["polls"] += 1
                done = tool["polls"] >= len(log)
                status = tool["final"] if done else "running"
                self.reply({"id": 7, "status": status, "rows_synced": 42})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Tool)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("SYNC_API_URL", f"http://127.0.0.1:{server.server_port}/")
    monkeypatch.setenv("SYNC_API_TOKEN", "secret-token")
    relative = "docs/examples/python_scripts/external_sync.py"
    assert f'--8<-- "{relative}"' in (ROOT / "docs/guides/python-scripts.md").read_text()
    spec = importlib.util.spec_from_file_location("external_sync", ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    config = parse_config(
        {
            "Secrets": {"Source_type": "ENVIRONMENT"},
            "Orchestration": {"Project": "default"},
            "Engine": {"dev": {"Jdbc_url": "jdbc:sqlite:engine.db", "Schema": "main"}},
        },
        tmp_path / "craft-connector.yml",
    )
    task = ScriptTask(
        pipeline_code="EXAMPLE",
        task_code="sync",
        pipeline_run_id=2,
        pipeline_id=1,
        task_run_id=3,
        refresh_type="FULL",
        offset=None,
        input_params={"connection_id": "orders", "poll_seconds": 0},
        task_params={},
        force=False,
        config=config,
        logger=logging.getLogger("example.sync"),
    )
    try:
        with caplog.at_level(logging.INFO, logger="example.sync"):
            result = module.run(task)
        assert (result.row_count, result.variables) == (42, {"sync_job_id": 7})
        assert tool["started"] == 1
        messages = [record.getMessage() for record in caplog.records]
        assert "[sync] extracting orders" in messages and "[sync] loaded 42 rows" in messages
        assert messages.count("[sync] loaded 42 rows") == 1
        assert not any("secret-token" in message for message in messages)
        # A retried attempt follows the sync already running instead of starting another.
        tool.update(running=[{"id": 7, "status": "running"}], polls=0)
        module.run(task)
        assert tool["started"] == 1
        tool.update(running=[], polls=0, final="failed")
        with pytest.raises(PermanentError, match="sync job 7 for orders: failed"):
            module.run(task)
        tool["error"] = 503
        with pytest.raises(TransientError, match=r"HTTP 503; retry") as raised:
            module.run(task)
        assert "secret-token" not in str(raised.value)
    finally:
        server.shutdown()
