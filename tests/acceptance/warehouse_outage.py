"""Exercise a stopped Iceberg REST service in a dedicated local Compose run."""

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context

import pytest

from etl_craft.core.errors import HandlerError, TransientError
from etl_craft.handlers import sql
from fixtures.services import REPO_ROOT, require


@pytest.mark.harness
@pytest.mark.timeout(240)
@pytest.mark.skipif(
    os.environ.get("ETL_CRAFT_TEST_STOP_ICEBERG_REST") != "1",
    reason="stops a shared container; run alone with ETL_CRAFT_TEST_STOP_ICEBERG_REST=1",
)
@pytest.mark.parametrize("sql_world", ["trino_iceberg"], indirect=True)
def test_catalog_outage_reports_unreadable_targets(sql_world, tmp_path):
    require("iceberg_rest")
    world = sql_world
    source = "SELECT CAST(1 AS BIGINT) AS id, CAST('a' AS VARCHAR(20)) AS name"
    tasks = []
    for action in ("SCD2_MERGE", "OVERWRITE_TABLE", "APPEND_TABLE"):
        target = f"outage_{action.lower()}"
        world.setup(target, source, action)
        params = (
            {"MERGE_KEY": "id", "MERGE_COMPARE_COLUMNS": "name"} if action == "SCD2_MERGE" else {}
        )
        tasks.append(
            (
                world.task(
                    f"write_{target}",
                    SQL_ACTION=action,
                    TARGET_OBJECT=target,
                    SELECT_QUERY=source,
                    **params,
                ),
                world.name(target),
            )
        )

    def execute(context, target):
        with pytest.raises(HandlerError) as caught:
            sql.run(context, world.engine_db)
        message = str(caught.value)
        assert target in message
        assert "ICEBERG_CATALOG_ERROR" in message
        assert "could not be read" in message
        assert "check it, then recover the run" in message
        assert "does not exist" not in message

    def compose(*args):
        subprocess.run(("docker", "compose", *args), cwd=REPO_ROOT, check=True, timeout=120)

    try:
        compose("stop", "iceberg-rest")
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = [pool.submit(copy_context().run, execute, *task) for task in tasks]
            query = f"SELECT * FROM {tasks[0][1]}"
            futures.extend(
                (
                    pool.submit(copy_context().run, _probe_deadline, world, query),
                    pool.submit(copy_context().run, _agent_deadline, world, query, tmp_path),
                )
            )
            for future in futures:
                future.result(timeout=120)
    finally:
        compose("restart", "iceberg-rest", "trino")
        compose("up", "-d", "--wait", "--wait-timeout", "90", "trino")


def _probe_deadline(world, query):
    from etl_craft.execution.event_probe import probe_sql
    from etl_craft.handlers.event_wait import read_event

    event = read_event(world.config, {"EVENT_SQL": query})
    with pytest.raises(TransientError, match=r"EVENT_SQL warehouse probe exceeded its 2s"):
        probe_sql(world.config, event, 2, None)


def _agent_deadline(world, query, tmp_path):
    import sys
    from pathlib import Path
    from tempfile import TemporaryDirectory
    from unittest.mock import Mock

    from etl_craft.agent.loop import AgentLoop
    from etl_craft.agent.running_task import RunningTask
    from etl_craft.core.enums import AttemptStatus, SlotKind
    from etl_craft.core.ownership import attempt_holder
    from etl_craft.core.text import sha256_hex
    from etl_craft.engine.resource_locks import holder_tag
    from etl_craft.execution.processes import ChildSpec, run_child

    client = Mock(token="local-trino-agent")
    tag = holder_tag(attempt_holder(42, sha256_hex(client.token.encode())))
    url = world.warehouse.url
    script = (
        "from trino.dbapi import connect\n"
        f"conn = connect(host={url.host!r}, port={url.port!r}, user='etl', source={tag!r})\n"
        f"conn.cursor().execute({query!r}).fetchall()\n"
    )
    agent = object.__new__(AgentLoop)
    agent.client = client
    agent.config = world.config
    temporary = TemporaryDirectory(dir=tmp_path)
    try:
        folder = Path(temporary.name)
        spec = ChildSpec((sys.executable, "-c", script), timeout_seconds=2)
        outcome = run_child(spec)
        assert outcome.timed_out, outcome.output_tail
        task = RunningTask(42, SlotKind.WAREHOUSE, folder, temporary, 1000)
        task.started_reported = True
        task.timeout_label = (
            "P.write_outage_scd2_merge: task exceeded its 2s limit "
            "(task parameter TASK_TIMEOUT_SECONDS)"
        )
        assert agent._finish(task, outcome)
    finally:
        temporary.cleanup()
    ending = client.call.call_args.args[1]
    assert ending.status == AttemptStatus.TIMED_OUT
    assert "P.write_outage_scd2_merge" in ending.error_message
    assert "2s limit (task parameter TASK_TIMEOUT_SECONDS)" in ending.error_message
    assert f"in-flight warehouse queries cancelled for session {tag}" in ending.error_message
    assert "check the warehouse, or raise the limit" in ending.error_message
