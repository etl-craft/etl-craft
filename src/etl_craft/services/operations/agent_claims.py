"""PostgreSQL claims reserve per-agent and shared-host capacity in one transaction."""

import asyncio
import json
import re
import time
from dataclasses import dataclass, fields, replace

from sqlalchemy.engine import Connection, Row

from etl_craft.core.actor import ActorKind, acting_as
from etl_craft.core.agent_resources import AgentResources
from etl_craft.core.enums import ActionName, AgentStatus, SlotKind, TokenKind, TriggerKind, YesNo
from etl_craft.core.errors import PermissionDeniedError, RunRefusedError, UsageError
from etl_craft.core.faults import fault_point
from etl_craft.core.ownership import attempt_holder
from etl_craft.core.text import sha256_hex
from etl_craft.core.time import as_utc
from etl_craft.engine import agent_receipts, agent_transitions
from etl_craft.engine.agent_receipts import Receipt, ReceiptKey
from etl_craft.engine.agent_state import fence
from etl_craft.engine.notifications import agent_channel, notification_hub, pool_channel
from etl_craft.engine.placement import require_pool
from etl_craft.engine.queries import statement
from etl_craft.execution.attempt_records import refuse_attempt
from etl_craft.execution.context import build_task_context
from etl_craft.execution.limits import task_timeout_seconds
from etl_craft.services.operations.agent_capacity import available, pool_headroom
from etl_craft.services.operations.agent_models import AgentClaim, AgentReply
from etl_craft.services.operations.agent_receipts import receipt_key
from etl_craft.services.operations.agents import check_agent
from etl_craft.services.operations.child_admission import check_child_start
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.serialization import from_json
from etl_craft.services.operations.tokens import TokenGrant, issue_token


@dataclass(frozen=True)
class ClaimedWork:
    """One durably claimed attempt and the caller's bearer credential."""

    attempt_id: int
    work: Row[tuple[object, ...]]
    credential: str
    budget: float


def claim_once(ctx: OperationContext, request: AgentClaim, agent_id: int) -> AgentReply | None:
    """Claim one attempt or return the keyed claim committed before a lost response."""
    key = receipt_key(ctx, ActionName.AGENT_CLAIM, request)
    credential = request.proposed_credential
    if key is not None and (
        credential is None or re.fullmatch(r"[A-Za-z0-9_-]{43}", credential) is None
    ):
        raise UsageError(
            "agent claim: expected a 32-byte URL-safe attempt credential for its request key; "
            "generate a fresh credential and retry"
        )
    result = _reserve(ctx, request, agent_id, key)
    return _reply(ctx, result) if isinstance(result, ClaimedWork) else result


def _reserve(
    ctx: OperationContext, request: AgentClaim, agent_id: int, key: ReceiptKey | None
) -> AgentReply | ClaimedWork | None:
    with ctx.engine.begin() as conn:
        candidates = conn.execute(statement(conn, "agent_host_lock"), {"agent_id": agent_id}).all()
        agent = _claim_agent(conn, ctx, agent_id)
        if key is not None and (receipt := agent_receipts.read(conn, key)) is not None:
            assert request.proposed_credential is not None
            return _resume(conn, agent_id, request.proposed_credential, receipt)
        resources = from_json(AgentResources, json.loads(agent.resource_report))
        commands = conn.execute(statement(conn, "agent_commands"), {"agent_id": agent_id}).first()
        attempts = conn.execute(
            statement(conn, "agent_control_work"), {"owner": str(agent_id)}
        ).all()
        if commands is not None or any(
            a.cancel_requested_at is not None or a.cleanup for a in attempts
        ):
            return AgentReply(
                {
                    "controls_pending": True,
                    "cleanup": [int(a.attempt_id) for a in attempts if a.cleanup],
                }
            )
        if agent.status != AgentStatus.ACTIVE:
            return None
        free, cpu, memory = available(conn, agent_id, resources)
        claimed = agent_transitions.claim_queued_attempt(
            conn,
            agent_id,
            agent.pool,
            {
                f"{kind.lower()}_free": free[kind] > 0 and kind in request.free_kinds
                for kind in (SlotKind.PYTHON, SlotKind.WAREHOUSE)
            }
            | {
                "cpu_free": cpu,
                "memory_free_mb": memory,
                "warehouse_limit": ctx.config.max_warehouse_queries,
            },
            tuple(
                sorted({int(row.pipeline_id) for row in candidates if row.pipeline_id is not None})
            ),
        )
        if claimed is None:
            from etl_craft.engine.placement import record_wait_reasons

            record_wait_reasons(
                conn,
                ctx.config.max_warehouse_queries,
                pool=agent.pool,
                resources=pool_headroom(conn, agent.pool),
            )
            return None
        work = conn.execute(statement(conn, "agent_work"), {"attempt_id": claimed.attempt_id}).one()
        refusal = (
            check_child_start(ctx.engine, ctx.config, conn, work.pipeline_run_id)
            if work.started_by_kind != ActorKind.SYSTEM
            or work.trigger_kind == TriggerKind.PIPELINE_TASK
            else None
        )
        if refusal is not None:
            refuse_attempt(conn, claimed.attempt_id, refusal, ctx.config.logs.tail_bytes)
            return None
        attempt = int(claimed.attempt_id)
        credential = _issue_credential(ctx, conn, attempt, agent, request.proposed_credential)
        if key is not None:
            agent_receipts.record(
                conn,
                key,
                Receipt(attempt, sha256_hex(credential.encode()), {"attempt_id": attempt}),
            )
        return ClaimedWork(
            attempt, work, credential, (claimed.lease_expires_at - claimed.db_now).total_seconds()
        )


def _claim_agent(conn: Connection, ctx: OperationContext, agent_id: int) -> Row[tuple[object, ...]]:
    """Validate the registration and subscribe before observing the available work."""
    agent = conn.execute(statement(conn, "agent_get"), {"agent_id": agent_id}).one_or_none()
    if agent is None or agent.status == AgentStatus.GONE:
        raise RunRefusedError(f"agent {agent_id}: GONE or missing; stop children and register")
    require_pool(conn, agent.pool, f"agent {agent_id}", token_id=agent_id)
    hub = notification_hub(ctx.config, ctx.engine)
    hub.subscribe(pool_channel(agent.pool), agent_channel(agent_id))
    if not agent.credential_live:
        raise PermissionDeniedError(
            f"agent {agent_id}: credential is no longer valid; expected a live agent token "
            "and active account; stop children and issue a new agent token"
        )
    return agent


def _resume(conn: Connection, agent_id: int, credential: str, receipt: Receipt) -> ClaimedWork:
    attempt = receipt.attempt_id
    if attempt is None or receipt.credential_sha256 != sha256_hex(credential.encode()):
        raise RunRefusedError(
            "agent claim: receipt lacks the committed credential identity; "
            "stop this claim and inspect the Engine DB"
        )
    fence(conn, attempt, str(agent_id))
    row = conn.execute(statement(conn, "transition_row_attempt"), {"row_id": attempt}).one()
    now = conn.execute(statement(conn, "agent_now")).scalar_one()
    work = conn.execute(statement(conn, "agent_work"), {"attempt_id": attempt}).one()
    return ClaimedWork(
        attempt, work, credential, (as_utc(row.lease_expires_at) - as_utc(now)).total_seconds()
    )


def _issue_credential(
    ctx: OperationContext,
    conn: Connection,
    attempt_id: int,
    agent: Row[tuple[object, ...]],
    credential: str | None,
) -> str:
    return issue_token(
        conn,
        ctx.actor.name,
        TokenGrant(
            agent.credential_account_id,
            agent.credential_account_name,
            TokenKind.ATTEMPT,
            None,
            attempt_id=attempt_id,
        ),
        token=credential,
    ).token


def _reply(ctx: OperationContext, claim: ClaimedWork) -> AgentReply:
    """Build dispatched task metadata after the claim and its receipt commit."""
    work = claim.work
    task_run_id = int(work.task_run_id)
    force, rerun = work.force_flag == YesNo.YES, work.rerun_flag == YesNo.YES
    fault_point("agent.after_claim")
    context = build_task_context(ctx.engine, ctx.config, task_run_id, force=force, rerun=rerun)
    context = replace(context, attempt_id=claim.attempt_id, owner=str(work.owner_id))
    metadata = {
        f.name: getattr(context, f.name)
        for f in fields(context)
        if f.name != "config" and not f.name.startswith("_")
    }
    return AgentReply(
        {
            "task": metadata,
            "credential": claim.credential,
            "holder_id": attempt_holder(claim.attempt_id, ctx.credential_digest or ""),
            "lease_seconds": claim.budget,
            "timeout_seconds": task_timeout_seconds(
                context.task_params, ctx.config, task=context.task_code
            ),
        }
    )


async def claim(ctx: OperationContext, request: AgentClaim) -> AgentReply:
    """Long-poll a shared LISTEN session for at most thirty seconds, ending early on shutdown."""
    with acting_as(ctx.actor):
        agent_id = check_agent(ctx, request)
        hub = notification_hub(ctx.config, ctx.engine)
        deadline = time.monotonic() + 30
        while ctx.shutdown is None or not ctx.shutdown.is_set():
            generation = hub.generation
            found = await asyncio.to_thread(claim_once, ctx, request, agent_id)
            if found is not None:
                return found
            if time.monotonic() >= deadline:
                break
            await hub.wait_async(generation, min(10, deadline - time.monotonic()), ctx.shutdown)
    return AgentReply()
