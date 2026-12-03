"""Agent capacity: reservations count against an agent only where its cgroup is shared."""

import json
from dataclasses import replace

import pytest

from etl_craft.core.enums import SlotKind
from etl_craft.core.resources import GIB, Host, discover
from etl_craft.services.operations.agent_capacity import AgentUsage, available
from etl_craft.services.operations.serialization import encode
from fixtures.agents import resources

pytestmark = pytest.mark.unit


def container(name: str, namespace: str):
    """An agent in its own container: it sees its cgroup as ``/`` and reads ``cpu.max``."""
    measured = resources(cpus=2, memory=GIB, scope="/", node="k3d-node", host=name)
    return replace(measured, allocation=replace(measured.allocation, namespace=namespace))


def free_cpu(agent, other) -> float:
    """The CPU left to ``agent`` (id 1) while ``other`` (id 2) runs one 1-CPU task."""
    usage = [AgentUsage(2, json.dumps(encode(other)), SlotKind.WAREHOUSE, 1.0, 128, 1)]
    return available(None, 1, agent, usage=usage)[1]


def test_containers_on_one_node_keep_their_own_cpu_while_another_runs_a_task():
    alone = free_cpu(container("a", "cgroup:[1]"), container("b", "cgroup:[2]"))
    shared = free_cpu(container("a", "cgroup:[1]"), container("b", "cgroup:[1]"))
    assert shared == pytest.approx(alone - 1)
    assert alone >= 1, "a 1-CPU task must still fit beside the other container's task"


def test_discovery_records_the_cgroup_namespace():
    host = Host({"/proc/self/cgroup": "0::/\n"}.get, lambda: 2, 2, 4 * GIB, "cgroup:[7]")
    assert discover(host).namespace == "cgroup:[7]"
