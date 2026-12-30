"""Atomic agent attempt endings, replay receipts and load-rule count persistence."""

from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy.engine import Connection, Row

from etl_craft.core.counts import NO_COUNTS
from etl_craft.core.enums import (
    ActionName,
    ActionOutcome,
    AgentReport,
    AttemptStatus,
    Handler,
)
from etl_craft.core.errors import PermissionDeniedError, StaleTransitionError, UsageError
from etl_craft.core.faults import fault_point
from etl_craft.core.text import sha256_hex
from etl_craft.engine import (
    agent_receipts,
    attempt_cancellation,
    controls,
    transitions,
)
from etl_craft.engine.agent_receipts import Receipt, ReceiptKey
from etl_craft.engine.agent_state import fence
from etl_craft.engine.attempt_resources import AttemptResources, record_resources
from etl_craft.engine.audit import ActionRequest
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.load_rules import AttemptScope, record_load_rule_counts
from etl_craft.services.operations import log_storage
from etl_craft.services.operations.agent_models import AgentReply, AgentTask
from etl_craft.services.operations.agent_receipts import receipt_key
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.serialization import encode


def end_report(ctx: OperationContext, request: AgentTask) -> AgentReply:
    """Commit the independent task result before trying external log publication."""
    _commit_end(ctx, request)
    resources = AttemptResources(request.peak_rss_bytes, request.cpu_seconds)
    record_resources(ctx.engine, request.attempt_id, str(ctx.credential_token_id), resources)
    fault_point("logs.after_outcome")
    log_storage.publish(ctx, request.attempt_id)
    return AgentReply()


def _commit_end(ctx: OperationContext, request: AgentTask) -> AgentReply:
    """Commit outcome, summary, checkpoint, consumption, load-rule counts and receipt together."""
    status = _require_end_status(request)
    identity = receipt_key(ctx, f"{ActionName.AGENT_REPORT} {request.operation}", request)
    digest = (
        ""
        if identity is not None
        else sha256_hex(json.dumps(encode(request), sort_keys=True).encode())
    )
    owner = str(ctx.credential_token_id)
    with ctx.engine.begin() as conn:
        if identity is not None and agent_receipts.read(conn, identity) is not None:
            return AgentReply()
        row = conn.execute(
            statement(conn, "agent_work"), {"attempt_id": request.attempt_id}
        ).one_or_none()
        if (
            identity is None
            and row is not None
            and row.owner_id == owner
            and _legacy_end_replayed(conn, request.attempt_id, digest)
        ):
            return AgentReply()
        if _observe_trigger_exit(conn, ctx, request, row):
            if identity is not None:
                agent_receipts.record(conn, identity, Receipt(request.attempt_id, None, {}))
            return AgentReply()
        fence(conn, request.attempt_id, owner)
        _apply_attempt_ending(conn, ctx, request, row, owner, status)
        _record_end(conn, ctx, request, row, identity, digest)
    return AgentReply()


def _require_end_status(request: AgentTask) -> AttemptStatus:
    if request.status is None:
        raise UsageError("agent report: `status` is required for this operation")
    if request.status not in {
        AttemptStatus.SUCCESS,
        AttemptStatus.FAILED,
        AttemptStatus.TIMED_OUT,
        AttemptStatus.CANCELLED,
    }:
        raise UsageError(
            f"agent ending {request.status}: expected SUCCESS, FAILED, TIMED_OUT or CANCELLED"
        )
    return request.status


def _apply_attempt_ending(
    conn: Connection,
    ctx: OperationContext,
    request: AgentTask,
    row: Row[tuple[object, ...]] | None,
    owner: str,
    status: AttemptStatus,
) -> None:
    observed = ending_identity(row, request) and ctx.credential_attempt_id is None
    if request.failure is not None:
        transitions.record_attempt_failure(
            conn,
            request.attempt_id,
            request.failure,
            anchors=request.error_anchors if status == AttemptStatus.FAILED else None,
        )
    if status == AttemptStatus.CANCELLED and request.queries_ended:
        attempt_cancellation.acknowledge_cancellation(conn, request.attempt_id, owner)
    transitions.finish_attempt(
        conn,
        request.attempt_id,
        status,
        ctx.actor,
        owner=owner,
        counts=request.counts or NO_COUNTS,
        error_message=request.error_message,
        task_log="\n\n".join(
            part
            for part in (
                request.task_log,
                log_storage.tail(conn, request.attempt_id, ctx.config.logs.tail_bytes),
            )
            if part
        )
        or None,
        exit_code=request.exit_code,
        offset=request.offset,
    )
    if request.load_rule_counts and row is not None:
        record_load_rule_counts(
            conn,
            AttemptScope(
                int(row.project_id),
                int(row.pipeline_run_id),
                int(row.task_run_id),
                request.attempt_id,
            ),
            request.load_rule_counts,
        )
    log_storage.ensure_source(conn, request.attempt_id)
    if observed:
        controls.observe_exit(conn, request.attempt_id, queries_ended=request.queries_ended)


def _legacy_end_replayed(conn: Connection, attempt_id: int, digest: str) -> bool:
    """Honor an a6 agent's original unkeyed ending receipt."""
    receipt = conn.execute(
        statement(conn, "agent_ending_receipt"), {"attempt_text": str(attempt_id)}
    ).one_or_none()
    if receipt is None:
        return False
    if receipt.request_sha256 != digest:
        raise StaleTransitionError(
            f"attempt {attempt_id}: ending differs from its committed report; "
            "keep the original ending"
        )
    return True


def _record_end(
    conn: Connection,
    ctx: OperationContext,
    request: AgentTask,
    row: Row[tuple[object, ...]] | None,
    identity: ReceiptKey | None,
    digest: str,
) -> None:
    """Keep the END evidence used by the version of the sender."""
    if identity is not None:
        agent_receipts.record(conn, identity, Receipt(request.attempt_id, None, {}))
        return
    ActionRequest(
        ActionName.AGENT_REPORT,
        {
            "attempt_id": str(request.attempt_id),
            "operation": AgentReport.END,
            "request_sha256": digest,
        },
        datetime.now(UTC),
        actor=ctx.actor,
        outcome=ActionOutcome.SUCCESS,
        project_id=None if row is None else int(row.project_id),
        exit_code=request.exit_code,
    ).write(conn)


def _observe_trigger_exit(
    conn: Connection, ctx: OperationContext, request: AgentTask, row: Row[tuple[object, ...]] | None
) -> bool:
    """Record a dispatched trigger's reaped process, whether or not it heard of its dispatch."""
    if (
        row is None
        or row.owner_id != str(ctx.credential_token_id)
        or ctx.credential_attempt_id is not None
        or row.status not in {AttemptStatus.HANDED_OFF, AttemptStatus.SUCCESS}
    ):
        return False
    from etl_craft.services.operations.triggers import trigger_context_handler

    trigger = conn.execute(
        statement(conn, "trigger_context"), {"task_run_id": row.task_run_id}
    ).one_or_none()
    if trigger_context_handler(trigger) != Handler.RUN_PIPELINE or not ending_identity(
        row, request
    ):
        return False
    controls.observe_exit(conn, request.attempt_id, queries_ended=request.queries_ended)
    return True


def ending_identity(row: Row[tuple[object, ...]] | None, request: AgentTask) -> bool:
    """Admit only an observation of the recorded PID and birth.

    Without a recorded one the agent's word counts that its process has ended, or never started.
    A cancellation can concern a process that an earlier agent started, so it has to name it.
    """
    supplied = request.pid is not None or request.process_start is not None
    if row is not None and row.pid is None:
        return supplied or request.operation != AgentReport.CANCEL
    if not supplied:
        return False
    if row is None or (request.pid, request.process_start) != (row.pid, row.process_start):
        raise PermissionDeniedError(
            f"attempt {request.attempt_id}: ending process identity differs from its "
            "recorded PID/birth; expected the admitted task process; report only the "
            "process this supervisor started and observed"
        )
    return request.process_start is not None
