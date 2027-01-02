"""Agent registration, resource accounting and operator commands behind one service."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, replace
from datetime import datetime
from typing import ClassVar
from uuid import uuid4

from sqlalchemy import bindparam
from sqlalchemy.engine import Connection, Row

from etl_craft import __version__
from etl_craft.core.agent_resources import AgentResources, capacity
from etl_craft.core.compatibility import require_peer_version
from etl_craft.core.enums import (
    ActionName,
    AgentStatus,
    ApiRole,
    AttemptStatus,
    DeploymentTopology,
    SlotKind,
)
from etl_craft.core.errors import (
    PermissionDeniedError,
    RunRefusedError,
    StaleTransitionError,
    UsageError,
)
from etl_craft.core.resources import MIB, TASK_COST, size_agent
from etl_craft.core.time import as_utc
from etl_craft.dialects.engine import for_engine
from etl_craft.engine import agent_receipts, agent_transitions, resource_locks
from etl_craft.engine.agent_receipts import Receipt, ReceiptKey
from etl_craft.engine.agent_state import fence
from etl_craft.engine.notifications import agent_channel
from etl_craft.engine.queries import statement
from etl_craft.services.operations.agent_capacity import available
from etl_craft.services.operations.agent_models import (
    AgentControl,
    AgentLog,
    AgentRegister,
    AgentRenew,
    AgentReply,
    AgentRequest,
    AgentTask,
)
from etl_craft.services.operations.agent_receipts import receipt_key
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.permissions import condition_visibility
from etl_craft.services.operations.requests import NoInput
from etl_craft.services.operations.serialization import encode, from_json


@dataclass(frozen=True)
class AgentView:
    """Registry, pressure, live attempts and command acknowledgements from one read path."""

    agent_id: int
    pool: str
    host: str
    version: str
    status: AgentStatus
    heartbeat_at: datetime
    resources: AgentResources
    used: dict[str, int]
    free: dict[str, int]
    advertised_cpu: float
    advertised_memory_mb: int
    reserved_cpu: float
    reserved_memory_mb: int
    free_cpu: float
    free_memory_mb: int
    attempts: tuple[int, ...]
    pending_commands: tuple[dict[str, object], ...]
    running: tuple[AgentAttemptView, ...] = ()


@dataclass(frozen=True)
class AgentAttemptView:
    """A claimed or running attempt on an agent, named only where the reader sees its pipeline.

    ``sampled`` is false where the agent's platform takes no live samples; a sampled agent
    without a value for this attempt has not seen its process at a heartbeat yet.
    """

    attempt_id: int
    status: AttemptStatus
    slot_kind: SlotKind
    started_at: datetime | None
    pid: int | None
    project_code: str | None
    pipeline_code: str | None
    pipeline_run_id: int | None
    task_code: str | None
    attempt_number: int | None
    sampled: bool
    rss_bytes: int | None = None
    cpu_cores: float | None = None


def _running(
    attempt: Row[tuple[object, ...]],
    resources: AgentResources,
    visible: frozenset[int] | None,
) -> AgentAttemptView:
    samples = {s.attempt_id: s for s in resources.samples or ()}
    found = samples.get(int(attempt.attempt_id))
    if found is not None and found.pid != attempt.pid:
        found = None
    shown = visible is None or int(attempt.pipeline_id) in visible
    return AgentAttemptView(
        int(attempt.attempt_id),
        AttemptStatus(attempt.status),
        SlotKind(attempt.slot_kind),
        None if attempt.started_at is None else as_utc(attempt.started_at),
        None if attempt.pid is None else int(attempt.pid),
        str(attempt.project_code) if shown else None,
        str(attempt.pipeline_code) if shown else None,
        int(attempt.pipeline_run_id) if shown else None,
        str(attempt.task_code) if shown else None,
        int(attempt.attempt_number) if shown else None,
        resources.samples is not None,
        None if found is None else found.rss_bytes,
        None if found is None else found.cpu_cores,
    )


@dataclass(frozen=True)
class PoolCapacity:
    """Pool totals are visibility only; admission always fits one individual allocation."""

    pool: str
    agents: int
    advertised_cpu: float
    advertised_memory_mb: int
    reserved_cpu: float
    reserved_memory_mb: int
    free_cpu: float
    free_memory_mb: int


@dataclass(frozen=True)
class AgentsView:
    """One agents document shared with status and doctor."""

    SCHEMA: ClassVar[str] = "etl-craft/agents/1"
    agents: tuple[AgentView, ...]
    pools: tuple[PoolCapacity, ...] = ()
    deployment: DeploymentTopology | None = None


def check_agent(ctx: OperationContext, request: AgentRequest) -> int:
    """Derive identity from the authenticated credential and refuse incompatible roles."""
    require_peer_version(__version__, request.version, "agent")
    if ctx.credential_token_id is None:
        raise RunRefusedError("agent token identity is missing; use an issued agent token")
    if (
        ctx.config.deployment != DeploymentTopology.CONTROLLER_AGENTS
        or not for_engine(ctx.engine).supports_api_replicas
    ):
        raise RunRefusedError(
            f"Deployment.Topology={ctx.config.deployment}; agent execution requires "
            "CONTROLLER_AGENTS and PostgreSQL; choose that profile on the API and controller"
        )
    return ctx.credential_token_id


def resource_parameters(report: AgentResources) -> dict[str, object]:
    """Accept only capacities produced by the shared sizing rule, retaining unavailable reasons."""
    measurements = (report.allocation.cpus, report.allocation.memory, *report.pressure.values())
    if any(
        m.value is not None and (not math.isfinite(m.value) or m.value < 0) for m in measurements
    ):
        raise UsageError(
            "agent resources: expected finite nonnegative measurements; restart discovery"
        )
    if any(
        value is not None and value < 0
        for value in (
            report.ceilings.max_parallel_tasks,
            report.ceilings.python_slots,
            report.ceilings.warehouse_slots,
        )
    ):
        raise UsageError("agent resources: slot ceilings must be nonnegative; fix the agent flags")
    if any(
        sample.rss_bytes < 0 or not (sample.cpu_cores is None or 0 <= sample.cpu_cores < math.inf)
        for sample in report.samples or ()
    ):
        raise UsageError(
            "agent resources: expected nonnegative child memory and CPU samples; restart the agent"
        )
    expected = size_agent(report.allocation, report.ceilings)
    if report.sizing != expected:
        raise UsageError("agent resources: sizing differs from shared discovery; restart the agent")
    cpu, memory_mb = capacity(report)
    return {
        "cpu_capacity": cpu,
        "memory_capacity_mb": memory_mb,
        "capacity_source": report.capacity_source,
        "report": json.dumps(encode(report)),
        "python_slots": expected.python_slots.value,
        "warehouse_slots": expected.warehouse_slots.value,
    }


def register(ctx: OperationContext, request: AgentRegister) -> AgentReply:
    """Register one token; a duplicate live process cannot replace its capacity."""
    agent_id = check_agent(ctx, request)
    key = receipt_key(ctx, ActionName.AGENT_REGISTER, request)
    result: dict[str, object] = {"agent_id": agent_id, "lease_seconds": 60}
    with ctx.engine.begin() as conn:
        from etl_craft.engine.placement import require_pool

        if key is not None and (receipt := agent_receipts.read(conn, key)) is not None:
            return AgentReply(receipt.result)

        require_pool(conn, request.pool, f"agent {agent_id}", token_id=agent_id)
        row = agent_transitions.register_agent(
            conn,
            {
                "agent_id": agent_id,
                "instance_id": request.instance_id or str(uuid4()),
                "pool": request.pool,
                "host": request.resources.host,
                "version": request.version,
                **resource_parameters(request.resources),
            },
        )
        if row is None:
            raise RunRefusedError(
                f"agent {agent_id}: registration already live; stop the other process or "
                "wait for reconciliation, and use a distinct token for each agent"
            )
        resource_locks.notify(conn)
        if key is not None:
            agent_receipts.record(conn, key, Receipt(None, None, result))
    return AgentReply(result)


def deregister(ctx: OperationContext, request: AgentRequest) -> AgentReply:
    """Withdraw capacity after the agent has drained all its task processes."""
    agent_id = check_agent(ctx, request)
    key = receipt_key(ctx, ActionName.AGENT_DEREGISTER, request)
    with ctx.engine.begin() as conn:
        if key is not None and agent_receipts.read(conn, key) is not None:
            return AgentReply()
        attempts = conn.execute(statement(conn, "agent_attempts"), {"owner": str(agent_id)}).all()
        if attempts:
            raise RunRefusedError(
                f"agent {agent_id}: still owns live attempts; drain before exiting"
            )
        row = conn.execute(statement(conn, "agent_get"), {"agent_id": agent_id}).one_or_none()
        if row is None:
            raise RunRefusedError(
                f"agent {agent_id}: not registered; register before deregistering"
            )
        agent_transitions.heartbeat_agent(
            conn,
            {
                "agent_id": agent_id,
                "status": AgentStatus.GONE,
                **resource_parameters(from_json(AgentResources, json.loads(row.resource_report))),
            },
        )
        resource_locks.notify(conn)
        if key is not None:
            agent_receipts.record(conn, key, Receipt(None, None, {}))
    return AgentReply()


def renew(ctx: OperationContext, request: AgentRenew) -> AgentReply:
    """Renew the known live attempts using the database clock and return pending controls."""
    agent_id = check_agent(ctx, request)
    key = receipt_key(ctx, ActionName.AGENT_RENEW, request)
    if ctx.credential_attempt_id is not None:
        return _renew_child(ctx, agent_id, key)
    with ctx.engine.begin() as conn:
        if key is not None and (receipt := agent_receipts.read(conn, key)) is not None:
            return AgentReply(receipt.result)
        result = _renew_host(conn, agent_id, request)
        if key is not None:
            agent_receipts.record(conn, key, Receipt(None, None, result))
    return AgentReply(result)


def _renew_host(conn: Connection, agent_id: int, request: AgentRenew) -> dict[str, object]:
    row = conn.execute(statement(conn, "agent_get"), {"agent_id": agent_id}).one_or_none()
    if row is None or row.status == AgentStatus.GONE:
        raise RunRefusedError(f"agent {agent_id}: GONE or unregistered; stop children and restart")
    if request.status == AgentStatus.GONE:
        raise UsageError("renew status GONE is refused; drain and deregister instead")
    previous = from_json(AgentResources, json.loads(row.resource_report))
    if (
        previous.capacity_source != request.resources.capacity_source
        or previous.node_id != request.resources.node_id
        or previous.allocation.scope != request.resources.allocation.scope
    ):
        raise RunRefusedError(f"agent {agent_id}: host identity changed; stop and register again")
    updated = agent_transitions.heartbeat_agent(
        conn,
        {
            "agent_id": agent_id,
            "status": request.status,
            **resource_parameters(request.resources),
        },
    )
    if updated is None:
        raise RunRefusedError(
            f"agent {agent_id}: heartbeat expired; stop children and register again"
        )
    renewed = []
    for attempt in request.attempts:
        lease = conn.execute(
            statement(conn, "agent_renew_attempt"),
            {
                "attempt_id": attempt,
                "owner": str(agent_id),
            },
        ).one_or_none()
        if lease is not None:
            conn.execute(
                statement(conn, "agent_renew_locks"),
                {
                    "attempt_id": attempt,
                    "owner": str(agent_id),
                },
            )
            renewed.append(attempt)
    now = conn.execute(statement(conn, "agent_now")).scalar_one()
    for command in request.acknowledged_commands:
        conn.execute(
            statement(conn, "agent_command_ack"),
            {
                "command_id": command,
                "agent_id": agent_id,
                "now": now,
            },
        )
    commands = tuple(
        dict(r._mapping)
        for r in conn.execute(statement(conn, "agent_commands"), {"agent_id": agent_id})
    )
    cancel = tuple(
        int(r.attempt_id)
        for r in conn.execute(statement(conn, "agent_attempts"), {"owner": str(agent_id)})
        if r.cancel_requested_at is not None
    )
    return {"renewed": renewed, "cancel": cancel, "commands": commands, "lease_seconds": 60}


def _renew_child(ctx: OperationContext, agent_id: int, key: ReceiptKey | None) -> AgentReply:
    """Renew one fenced lease without accepting agent capacity or control changes."""
    attempt_id = ctx.credential_attempt_id
    assert attempt_id is not None
    result: dict[str, object] = {"renewed": [attempt_id], "lease_seconds": 60}
    with ctx.engine.begin() as conn:
        if key is not None and (receipt := agent_receipts.read(conn, key)) is not None:
            return AgentReply(receipt.result)
        fence(conn, attempt_id, str(agent_id))
        parameters = {"attempt_id": attempt_id, "owner": str(agent_id)}
        renewed = conn.execute(statement(conn, "agent_renew_attempt"), parameters).one_or_none()
        if renewed is None:
            raise StaleTransitionError(
                f"attempt {attempt_id}: lease expired during renewal; expected a live lease; "
                "stop the child and reconcile before retrying"
            )
        conn.execute(statement(conn, "agent_renew_locks"), parameters)
        if key is not None:
            agent_receipts.record(conn, key, Receipt(attempt_id, None, result))
    return AgentReply(result)


def command(ctx: OperationContext, request: AgentControl) -> AgentReply:
    """Record an operator's command; the agent acknowledges it after applying it."""
    with ctx.engine.begin() as conn:
        require_live_agent(conn, request.agent_id)
        command_id = conn.execute(
            statement(conn, "agent_command_insert"),
            {
                "agent_id": request.agent_id,
                "command": request.command,
                "actor": ctx.actor.name,
                "kind": ctx.actor.kind,
                "now": conn.execute(statement(conn, "agent_now")).scalar_one(),
            },
        ).scalar_one()
        resource_locks.notify(conn, agent_channel(request.agent_id))
    return AgentReply({"command_id": command_id})


def require_live_agent(conn: Connection, agent_id: int) -> None:
    """Check the same registered state for command admission and inspection."""
    row = conn.execute(statement(conn, "agent_get"), {"agent_id": agent_id}).one_or_none()
    if row is None or row.status == AgentStatus.GONE:
        raise RunRefusedError(f"agent {agent_id}: GONE or missing; choose a live agent")


def registered_agents(conn: Connection, *, current: bool = False) -> list[Row[tuple[object, ...]]]:
    """Share the registry read, optionally excluding historical GONE registrations."""
    statuses = [status for status in AgentStatus if not current or status != AgentStatus.GONE]
    return list(
        conn.execute(
            statement(conn, "agent_list").bindparams(bindparam("statuses", expanding=True)),
            {"statuses": statuses},
        )
    )


def list_agents(ctx: OperationContext, request: NoInput) -> AgentsView:
    """Read measured resources and live ownership using the same service for every interface."""
    result = []
    with ctx.engine.connect() as conn:
        visible = None if ctx.role == ApiRole.ADMIN else frozenset(condition_visibility(conn, ctx))
        for row in registered_agents(conn):
            resources = from_json(AgentResources, json.loads(row.resource_report))
            attempts = tuple(
                conn.execute(statement(conn, "agent_attempts"), {"owner": str(row.agent_id)})
            )
            used: dict[str, int] = {
                kind: sum(a.slot_kind == kind for a in attempts) for kind in SlotKind
            }
            free, free_cpu, free_memory_mb = available(conn, row.agent_id, resources)
            cpu, memory_mb = capacity(resources)
            free = {
                kind: min(
                    slots,
                    int(free_cpu // TASK_COST[SlotKind(kind)][0]),
                    int(free_memory_mb * MIB // TASK_COST[SlotKind(kind)][1]),
                )
                for kind, slots in free.items()
            }
            now = as_utc(conn.execute(statement(conn, "agent_now")).scalar_one())
            stale = (now - as_utc(row.heartbeat_at)).total_seconds() >= 30
            status = AgentStatus.GONE if stale else AgentStatus(row.status)
            if status != AgentStatus.ACTIVE:
                free = dict.fromkeys(SlotKind, 0)
                free_cpu = free_memory_mb = 0
            commands = tuple(
                dict(r._mapping)
                for r in conn.execute(statement(conn, "agent_commands"), {"agent_id": row.agent_id})
            )
            result.append(
                AgentView(
                    row.agent_id,
                    row.pool,
                    row.host,
                    row.version,
                    status,
                    as_utc(row.heartbeat_at),
                    resources,
                    used,
                    free,
                    cpu,
                    memory_mb,
                    sum(
                        float(a.reserved_cpu) for a in attempts if as_utc(a.lease_expires_at) > now
                    ),
                    sum(
                        int(a.reserved_memory_mb)
                        for a in attempts
                        if as_utc(a.lease_expires_at) > now
                    ),
                    free_cpu,
                    free_memory_mb,
                    tuple(int(a.attempt_id) for a in attempts),
                    commands,
                    tuple(
                        _running(a, resources, visible)
                        for a in attempts
                        if a.status in (AttemptStatus.CLAIMED, AttemptStatus.RUNNING)
                    ),
                )
            )
    return AgentsView(tuple(result), _pools(result), ctx.config.deployment)


def _pools(agents: list[AgentView]) -> tuple[PoolCapacity, ...]:
    """Total each pool's agents for visibility; admission still fits one allocation."""
    pools = []
    for pool in sorted({agent.pool for agent in agents}):
        members = [agent for agent in agents if agent.pool == pool]
        pools.append(
            PoolCapacity(
                pool,
                len(members),
                sum(a.advertised_cpu for a in members),
                sum(a.advertised_memory_mb for a in members),
                sum(a.reserved_cpu for a in members),
                sum(a.reserved_memory_mb for a in members),
                sum(a.free_cpu for a in members),
                sum(a.free_memory_mb for a in members),
            )
        )
    return tuple(pools)


def attempt_context(ctx: OperationContext, request: object) -> OperationContext:
    """Bind every attempt operation to its authenticated owner's recorded project."""
    if ctx.role != ApiRole.AGENT or not isinstance(request, (AgentTask, AgentLog)):
        return ctx
    attempt_id = request.attempt_id
    with ctx.engine.connect() as conn:
        work = conn.execute(statement(conn, "agent_work"), {"attempt_id": attempt_id}).one_or_none()
    if work is None or work.owner_id != str(ctx.credential_token_id):
        raise PermissionDeniedError(
            f"attempt {attempt_id}: not owned by this agent token; expected its own "
            "admitted project and attempt; use the credential issued for this attempt"
        )
    return replace(ctx, project_id=int(work.project_id), project=str(work.project_code))
