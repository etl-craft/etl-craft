"""Deterministic resource evidence for the agent and protocol tests."""

import tempfile
import threading
import time
from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

from etl_craft.agent.loop import AgentLoop
from etl_craft.agent.running_task import RunningTask
from etl_craft.config import ConnectionProfile
from etl_craft.core.agent_resources import AgentResources
from etl_craft.core.enums import AgentStatus, SlotKind, TableFormat
from etl_craft.core.resources import GIB, Allocation, Ceilings, Measurement, size_agent
from etl_craft.execution.processes import ChildResult, ChildSpec


def resources(cpus=4, memory=2 * GIB, scope="/host", node="node-a", host="agent-host"):
    allocation = Allocation(
        Measurement(cpus, "cpu.max", "test CPU allocation"),
        Measurement(memory, "memory.max", "test memory allocation"),
        4,
        2 * GIB,
        scope,
        datetime(2026, 10, 21, tzinfo=UTC),
    )
    ceilings = Ceilings(2, 2, 2)
    return AgentResources(host, node, allocation, ceilings, size_agent(allocation, ceilings))


def warehouse_config(url="jdbc:postgresql://localhost/none", **fields):
    """Return a config that names a warehouse; nothing connects to it."""
    profile = ConnectionProfile("WAREHOUSE", "test", url, "", "NONE")
    return SimpleNamespace(warehouse=profile, warehouse_table_format=TableFormat.NATIVE, **fields)


def agent_loop(client, *tasks, slots=(1, 1, 1)):
    """Return an agent without its threads; ``slots`` are its total, Python and warehouse ones."""
    loop = AgentLoop.__new__(AgentLoop)
    loop.client, loop.lock = client, threading.RLock()
    loop.stop, loop.closed, loop.wake = (threading.Event() for _ in range(3))
    loop.status, loop.commands, loop.error = AgentStatus.ACTIVE, (), None
    loop.pause = 0.1
    loop.config = warehouse_config()
    loop.tasks = {task.attempt_id: task for task in tasks}
    allocation = resources().allocation
    loop.resources = replace(resources(), sizing=size_agent(allocation, Ceilings(*slots)))
    return loop


def running_task(folder, attempt_id, outcome=None, **fields):
    """Return a Python task whose process still runs, or ended with ``outcome``."""
    process: Future[ChildResult] = Future()
    if outcome is not None:
        process.set_result(outcome)
    temporary = tempfile.TemporaryDirectory(dir=folder)
    fields = {"deadline": time.monotonic() + 45, "started_reported": True, **fields}
    return RunningTask(
        attempt_id, SlotKind.PYTHON, Path(temporary.name), temporary, future=process, **fields
    )


def exited(returncode=0, **fields):
    """Return how a task's process ended."""
    return ChildResult(
        ChildSpec(("python",)),
        returncode,
        fields.pop("timed_out", False),
        0.1,
        "",
        pid=4242,
        process_start="boot/17",
        **fields,
    )
