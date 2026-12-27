"""Fenced handler metadata, target ownership and atomic attempt endings over HTTP."""

from __future__ import annotations

import asyncio
import json
import logging
import math
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import TypeVar

from sqlalchemy.engine import Connection, Row

from etl_craft.config.targets import active_catalog
from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.counts import NO_COUNTS
from etl_craft.core.enums import (
    ActionName,
    ActionOutcome,
    AgentReport,
    AttemptStatus,
    ControlAcknowledgement,
    Handler,
    YesNo,
)
from etl_craft.core.erasure import ErasureReport
from etl_craft.core.errors import (
    LockTimeoutError,
    PermissionDeniedError,
    StaleTransitionError,
    UsageError,
)
from etl_craft.core.faults import fault_point
from etl_craft.core.ownership import attempt_holder
from etl_craft.core.text import qualify, sha256_hex
from etl_craft.core.time import as_utc
from etl_craft.engine import (
    agent_receipts,
    attempt_cancellation,
    attempt_starts,
    controls,
    locks,
    resource_locks,
    transitions,
)
from etl_craft.engine.agent_receipts import Receipt, ReceiptKey
from etl_craft.engine.agent_state import fence
from etl_craft.engine.attempt_resources import AttemptResources, record_resources
from etl_craft.engine.audit import ActionRequest
from etl_craft.engine.erasure_inputs import locked_inputs
from etl_craft.engine.notifications import notification_hub
from etl_craft.engine.protection_events import target_identity
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.engine.task_store import LocalTaskStore, TaskIdentity
from etl_craft.execution.bundle_files import prepare_task
from etl_craft.execution.context import build_task_context
from etl_craft.handlers.erasure import store_erase_written
from etl_craft.handlers.registry import TaskContext
from etl_craft.handlers.resources import LocalLocker
from etl_craft.handlers.sql.spec import WRITERS
from etl_craft.services.operations import log_storage
from etl_craft.services.operations.agent_models import AgentReply, AgentTask
from etl_craft.services.operations.agent_receipts import receipt_key
from etl_craft.services.operations.agents import check_agent
from etl_craft.services.operations.bundles import bundle_report
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.serialization import encode
from etl_craft.warehouse.connection import WAREHOUSE_LOCK_KEY, is_single_writer

T = TypeVar("T")
logger = logging.getLogger(__name__)


def required(value: T | None, name: str) -> T:
    """Refuse incomplete phase data before recording progress."""
    if value is None:
        raise UsageError(f"agent report: `{name}` is required for this operation")
    return value


def _context(ctx: OperationContext, request: AgentTask) -> TaskContext:
    with ctx.engine.begin() as conn:
        owner = str(ctx.credential_token_id)
        fence(conn, request.attempt_id, owner)
        work = conn.execute(
            statement(conn, "agent_work"), {"attempt_id": request.attempt_id}
        ).one_or_none()
        if work is None or work.owner_id != owner:
            raise StaleTransitionError(
                f"attempt {request.attempt_id}: expected this agent's owned attempt; "
                "report only the attempt admitted to this token"
            )
        task_run = int(work.task_run_id)
    context = build_task_context(
        ctx.engine,
        ctx.config,
        task_run,
        force=work.force_flag == YesNo.YES,
        rerun=work.rerun_flag == YesNo.YES,
    )
    if context.bundle_id is not None and request.operation != AgentReport.BUNDLE:
        context = prepare_task(ctx.engine, context)
    return replace(context, attempt_id=request.attempt_id, owner=str(ctx.credential_token_id))


def _store(ctx: OperationContext, task: TaskContext) -> LocalTaskStore:
    return LocalTaskStore(
        ctx.engine,
        task.config,
        TaskIdentity(
            task.pipeline_id,
            task.task_id,
            task.pipeline_run_id,
            task.task_run_id,
            task.attempt_id,
            task.owner,
            ctx.credential_digest,
        ),
        LocalLocker(ctx.engine, task.config),
        definition=task._definition,
        parameters=task.task_params,
    )


def _target(ctx: OperationContext, task: TaskContext, target: str) -> None:
    expected = task.task_params.get("TARGET_OBJECT")
    catalog = active_catalog(task.config)
    if expected is None or qualify(target, catalog).lower() != qualify(expected, catalog).lower():
        raise PermissionDeniedError(
            f"attempt {task.attempt_id}: target {target!r} is not its admitted target; "
            "use the target returned to this task"
        )
    lock = locks.target(expected, catalog)
    with ctx.engine.begin() as conn:
        fence(conn, required(task.attempt_id, "attempt_id"), task.owner or "")
        owned = conn.execute(
            statement(conn, "resource_lock_owned"),
            {
                "key": lock.key,
                "holder": attempt_holder(
                    required(task.attempt_id, "attempt_id"),
                    ctx.credential_digest or task.owner or "",
                ),
                "owner": task.owner,
            },
        ).scalar_one_or_none()
        if owned is None:
            raise StaleTransitionError(
                f"attempt {task.attempt_id}: no live lock on {target}; "
                "acquire it before target work"
            )


def _lock(ctx: OperationContext, task: TaskContext, request: AgentTask) -> AgentReply:
    key = required(request.lock_key, "lock_key")
    allowed = {}
    target_key = None
    if target := task.task_params.get("TARGET_OBJECT"):
        lock = locks.target(target, active_catalog(task.config))
        target_key = lock.key
        allowed[lock.key] = lock.name
    if task.handler == Handler.BUSINESS_RULES:
        for rule in _store(ctx, task).state().rules:
            lock = locks.business_rule(rule.business_rule_id, rule.business_rule_name)
            allowed[lock.key] = lock.name
    if is_single_writer(task.config):
        allowed[WAREHOUSE_LOCK_KEY] = "warehouse"
    if key not in allowed:
        raise PermissionDeniedError(
            f"attempt {task.attempt_id}: lock {key} is outside its resources; use its task lock"
        )
    holder = resource_locks.Holder(
        attempt_holder(request.attempt_id, ctx.credential_digest or task.owner or ""),
        task.owner or "",
        ctx.actor,
        request.attempt_id,
    )
    with ctx.engine.begin() as conn:
        if request.operation == AgentReport.UNLOCK:
            identity = receipt_key(ctx, f"{ActionName.AGENT_REPORT} {request.operation}", request)
            if identity is not None and agent_receipts.read(conn, identity) is not None:
                return AgentReply()
            fence(conn, request.attempt_id, holder.owner)
            resource_locks.release(conn, key, holder)
            if identity is not None:
                agent_receipts.record(conn, identity, Receipt(request.attempt_id, None, {}))
            return AgentReply()
        fence(conn, request.attempt_id, holder.owner)
        owned = conn.execute(
            statement(conn, "resource_lock_owned"),
            {
                "key": key,
                "holder": holder.holder_id,
                "owner": holder.owner,
            },
        ).scalar_one_or_none()
        attempt = (
            resource_locks.Acquisition(budget=0)
            if owned is not None
            else resource_locks.acquire(conn, key, allowed[key], holder, request.confirmed_holder)
        )
        row = conn.execute(statement(conn, "resource_lock_read"), {"key": key}).one_or_none()
        detail = "holder changed while waiting"
        if row is not None:
            held = (as_utc(row.db_now) - as_utc(row.acquired_at)).total_seconds()
            detail = f"holder={row.holder_id}, actor={row.actor}, held for {held:g}s"
        answer: dict[str, object] = {
            "acquired": attempt.budget is not None,
            "stale_holder": attempt.stale_holder,
            "resource": allowed[key],
            "holder": detail,
        }
        if (
            attempt.budget is not None
            and target is not None
            and key == target_key
            and task.handler == Handler.SQL
            and task.task_params.get("SQL_ACTION") in WRITERS
            and task.config.privacy_hmac_secret is not None
        ):
            answer["erasure_inputs"] = locked_inputs(conn, target_identity(task.config, target)[1])
        return AgentReply(answer)


async def _wait_lock(ctx: OperationContext, request: AgentTask) -> AgentReply:
    limit = request.lock_wait_seconds
    if not math.isfinite(limit) or not 0 <= limit <= 30:
        raise UsageError("lock_wait_seconds must be finite and between 0 and 30")
    deadline = time.monotonic() + limit
    hub = notification_hub(ctx.config, ctx.engine)
    with acting_as(ctx.actor), selected_project(ctx.project_id):
        while True:
            generation = hub.generation
            task = await asyncio.to_thread(_context, ctx, request)
            answer = await asyncio.to_thread(_lock, ctx, task, request)
            assert isinstance(answer.data, dict)
            # A stale holder goes back to the agent, which stops its statements and retries.
            stale = answer.data["stale_holder"]
            if answer.data["acquired"] or (stale and stale != request.confirmed_holder):
                return answer
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (ctx.shutdown is not None and ctx.shutdown.is_set()):
                raise LockTimeoutError(
                    f"{answer.data['resource']}: lock unavailable after {limit:g}s; "
                    f"{answer.data['holder']}; inspect its holder and retry"
                )
            await hub.wait_async(generation, min(1, remaining), ctx.shutdown)


def _credential_context(ctx: OperationContext) -> OperationContext:
    if ctx.credential_attempt_id is not None:
        with ctx.engine.connect() as conn:
            digest = conn.execute(
                statement(conn, "api_token_digest"), {"token_id": ctx.credential_token_id}
            ).scalar_one()
        ctx = replace(ctx, credential_digest=digest)
    return ctx


def _protection_report(ctx: OperationContext, request: AgentTask) -> AgentReply:
    """Parse and fence both operations before the common local event service."""
    from etl_craft.core.actor import acting_as

    target = required(request.target, "target")
    try:
        task = _context(ctx, request)
    except (StaleTransitionError, PermissionDeniedError) as error:
        raise type(error)(
            f"attempt {request.attempt_id}, target {target}: "
            "live-attempt/token/admitted-target/lock check "
            f"failed: {error}; stop this writer and obtain its "
            "current admitted attempt and target lock"
        ) from error
    from etl_craft.engine.run_definitions import for_run

    store = _store(ctx, task)
    with for_run(ctx.engine, task.pipeline_run_id), acting_as(SYSTEM_ACTOR):
        if request.operation == AgentReport.PROTECTION_READ:
            if request.protection_candidates is not None:
                return AgentReply(store.protection_match(target, request.protection_candidates))
            return AgentReply(store.protection_read(target, request.protection_cursor))
        protection = required(request.protection, "protection")
        return _store_receipt(
            ctx,
            request,
            task,
            store,
            lambda scoped: AgentReply(scoped.protection_event(target, protection)),
        )


def report(ctx: OperationContext, request: AgentTask) -> AgentReply | Awaitable[AgentReply]:
    """Apply this token's bounded task operation; no route accepts SQL or another task's ids."""
    check_agent(ctx, request)
    ctx = _credential_context(ctx)
    direct: dict[
        AgentReport, Callable[[OperationContext, AgentTask], AgentReply | Awaitable[AgentReply]]
    ] = {
        AgentReport.END: _end,
        AgentReport.CANCEL: _cancel,
        AgentReport.EXITED: _exited,
        AgentReport.LOCK: _wait_lock,
        AgentReport.PROTECTION_READ: _protection_report,
        AgentReport.PROTECTION_EVENT: _protection_report,
    }
    if request.operation in direct:
        return direct[request.operation](ctx, request)
    if request.operation == AgentReport.START and _trigger_start_replayed(ctx, request):
        return AgentReply({"trigger": True})
    task = _context(ctx, request)
    if request.operation == AgentReport.ALERT and task.handler == Handler.ALERT:
        return asyncio.to_thread(_alert_delivery, ctx, task, request)
    if request.operation == AgentReport.ERASURE:
        target = required(request.target, "target")
        return _external_report(ctx, request, lambda: _erasure(ctx, task, target))
    store = _store(ctx, task)
    if (
        request.operation in {AgentReport.ITEMS, AgentReport.ITEM_EVENT, AgentReport.ITEM_PREPARE}
        and task.handler != Handler.PYTHON
    ):
        raise PermissionDeniedError(
            f"attempt {task.attempt_id}: handler={task.handler}; expected PYTHON for item reports; "
            "report only this task's admitted work"
        )
    safe = {
        AgentReport.ITEM_EVENT,
        AgentReport.WATERMARK,
        AgentReport.UPLOAD_VALIDATION,
        AgentReport.EVENT_FILE_RESULT,
        AgentReport.ITEM_PREPARE,
        AgentReport.PUBLISH,
        AgentReport.RULE_BEGIN,
        AgentReport.RULE_END,
        AgentReport.SCRATCH_EVENT,
    }
    if request.operation in safe:
        return _store_receipt(ctx, request, task, store)
    return _store_report(ctx, request, task, store)


def _store_receipt(
    ctx: OperationContext,
    request: AgentTask,
    task: TaskContext,
    store: LocalTaskStore,
    run: Callable[[LocalTaskStore], AgentReply] | None = None,
) -> AgentReply:
    """Apply a store change and its receipt in one transaction; a replay returns the receipt."""
    apply = run or (lambda scoped: _store_report(ctx, request, task, scoped))
    key = receipt_key(ctx, f"{ActionName.AGENT_REPORT} {request.operation}", request)
    if key is None:
        return apply(store)
    with ctx.engine.begin() as conn:
        if (receipt := agent_receipts.read(conn, key)) is not None:
            return AgentReply(receipt.result["reply"])
        reply = apply(replace(store, transaction=conn))
        agent_receipts.record(
            conn, key, Receipt(request.attempt_id, None, {"reply": encode(reply.data)})
        )
    return reply


def _store_report(
    ctx: OperationContext, request: AgentTask, task: TaskContext, store: LocalTaskStore
) -> AgentReply:
    progress: dict[AgentReport, Callable[[], object]] = {
        AgentReport.UPLOADS: lambda: task.upload_inputs,
        AgentReport.UPLOAD_VALIDATION: lambda: store.validation_result(
            required(request.upload_id, "upload_id"), request.error_message
        ),
        AgentReport.EVENT_FILES: lambda: store.event_file_candidates(
            required(request.wait_code, "wait_code")
        ),
        AgentReport.EVENT_FILE_RESULT: lambda: store.event_file_result(
            required(request.wait_code, "wait_code"),
            required(request.file_path, "file_path"),
            (required(request.sha256, "sha256"), required(request.size_bytes, "size_bytes")),
            request.error_message,
        ),
        AgentReport.BUNDLE: lambda: bundle_report(ctx, task, request),
        AgentReport.STATE: lambda: store.state(task.task_params.get("SQL_ACTION") or task.handler),
        AgentReport.WATERMARK: lambda: _watermark(store, task, request),
        AgentReport.ITEMS: store.items,
        AgentReport.ITEM_PREPARE: lambda: store.prepare_items(request.item_keys),
        AgentReport.ITEM_EVENT: lambda: store.item_event(required(request.item, "item")),
    }
    if request.operation in progress:
        return AgentReply(progress[request.operation]())
    match request.operation:
        case AgentReport.UNLOCK:
            return _lock(ctx, task, request)
        case AgentReport.START:
            return _start(ctx, task, request)
        case AgentReport.TARGET:
            target = required(request.target, "target")
            _target(ctx, task, target)
            return AgentReply(store.target(target))
        case AgentReport.PUBLISH:
            publication = required(request.publication, "publication")
            _target(ctx, task, publication.target)
            store.publish(publication)
        case AgentReport.RULE_BEGIN:
            return AgentReply(store.begin_rule(required(request.rule_id, "rule_id")))
        case AgentReport.RULE_KEYS:
            return AgentReply(sorted(store.rule_keys(required(request.rule_id, "rule_id"))))
        case AgentReport.RULE_END:
            store.end_rule(required(request.rule_ending, "rule_ending"))
        case AgentReport.SCRATCH_LEFTOVERS:
            target = required(request.target, "target")
            _target(ctx, task, target)
            return AgentReply(list(store.scratch_leftovers(target)))
        case AgentReport.SCRATCH_EVENT:
            target = required(request.target, "target")
            _target(ctx, task, target)
            store.record_scratch_leftover(
                target,
                required(request.scratch_object, "scratch_object"),
                dropped=request.scratch_dropped,
                error_message=request.error_message,
            )
    return AgentReply()


def _trigger_start_replayed(ctx: OperationContext, request: AgentTask) -> bool:
    """Recognize a retried trigger START whose first answer was lost by its own handoff."""
    with ctx.engine.connect() as conn:
        return attempt_starts.handed_off_as(
            conn,
            request.attempt_id,
            str(ctx.credential_token_id),
            required(request.pid, "pid"),
            request.process_start,
        )


def _start(ctx: OperationContext, task: TaskContext, request: AgentTask) -> AgentReply:
    with ctx.engine.begin() as conn:
        fence(conn, request.attempt_id, task.owner or "")
        agent = conn.execute(
            statement(conn, "agent_get"), {"agent_id": ctx.credential_token_id}
        ).one()
        attempt_starts.ensure_attempt_started(
            conn,
            request.attempt_id,
            ctx.actor,
            owner=task.owner or "",
            process=attempt_starts.StartedProcess(
                agent.host, required(request.pid, "pid"), request.process_start
            ),
        )
    if task.handler == Handler.RUN_PIPELINE:
        from etl_craft.services.operations.task_process import execute_trigger

        execute_trigger(ctx.engine, task)
        return AgentReply({"trigger": True})
    from etl_craft.engine.timestamp_windows import recorded_start

    with ctx.engine.connect() as conn:
        started_at = recorded_start(conn, task.task_run_id, request.attempt_id)
    return AgentReply({"trigger": False, "started_at": started_at})


def _end(ctx: OperationContext, request: AgentTask) -> AgentReply:
    """Commit the independent task result before trying external log publication."""
    _commit_end(ctx, request)
    resources = AttemptResources(request.peak_rss_bytes, request.cpu_seconds)
    record_resources(ctx.engine, request.attempt_id, str(ctx.credential_token_id), resources)
    fault_point("logs.after_outcome")
    log_storage.publish(ctx, request.attempt_id)
    return AgentReply()


def _commit_end(ctx: OperationContext, request: AgentTask) -> AgentReply:
    """Commit outcome, summary, checkpoint, consumption and its idempotency receipt together."""
    status = required(request.status, "status")
    if status not in {
        AttemptStatus.SUCCESS,
        AttemptStatus.FAILED,
        AttemptStatus.TIMED_OUT,
        AttemptStatus.CANCELLED,
    }:
        raise UsageError(f"agent ending {status}: expected SUCCESS, FAILED, TIMED_OUT or CANCELLED")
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
        observed = _ending_identity(row, request) and ctx.credential_attempt_id is None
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
        log_storage.ensure_source(conn, request.attempt_id)
        if observed:
            controls.observe_exit(conn, request.attempt_id, queries_ended=request.queries_ended)
        _record_end(conn, ctx, request, row, identity, digest)
    return AgentReply()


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
    if trigger_context_handler(trigger) != Handler.RUN_PIPELINE or not _ending_identity(
        row, request
    ):
        return False
    controls.observe_exit(conn, request.attempt_id, queries_ended=request.queries_ended)
    return True


def _ending_identity(row: Row[tuple[object, ...]] | None, request: AgentTask) -> bool:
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


def _cancel(ctx: OperationContext, request: AgentTask) -> AgentReply:
    """Accept physical observations only from the pinned attempt's authenticated owner."""
    owner = str(ctx.credential_token_id)
    with ctx.engine.begin() as conn:
        row = conn.execute(
            statement(conn, "agent_control_owner"),
            {"attempt_id": request.attempt_id, "owner": owner},
        ).one_or_none()
        if row is None:
            raise PermissionDeniedError(
                f"attempt {request.attempt_id}: no pending control owned by agent {owner}; "
                "expected this token's pinned attempt; refresh the control request"
            )
        if row.status in {AttemptStatus.CLAIMED, AttemptStatus.RUNNING}:
            fence(conn, request.attempt_id, owner)
            if request.queries_ended:
                attempt_cancellation.acknowledge_cancellation(conn, request.attempt_id, owner)
        if _ending_identity(row, request) and ctx.credential_attempt_id is None:
            controls.observe_exit(conn, request.attempt_id, queries_ended=request.queries_ended)
        elif request.queries_ended and ctx.credential_attempt_id is None:
            controls.acknowledge(
                conn,
                request.attempt_id,
                ControlAcknowledgement.QUERIES,
                reason="agent confirmed tagged queries absent",
                checks=("tagged_queries_absent",),
            )
    if _ending_identity(row, request) and ctx.credential_attempt_id is None:
        resources = AttemptResources(request.peak_rss_bytes, request.cpu_seconds)
        record_resources(ctx.engine, request.attempt_id, owner, resources)
    from etl_craft.execution.control_flow import advance

    advance(
        ctx.engine,
        row.pipeline_run_id,
        observed=True,
        reason=request.error_message,
        config=ctx.config,
    )
    return AgentReply()


def _exited(ctx: OperationContext, request: AgentTask) -> AgentReply:
    """Record the observed exit of this agent's own process after its claim was fenced.

    A claim not yet reconciled answers pending, so the agent reports again after its loss.
    """
    owner = str(ctx.credential_token_id)
    with ctx.engine.begin() as conn:
        row = conn.execute(
            statement(conn, "agent_exit_owner"),
            {"attempt_id": request.attempt_id, "owner": owner},
        ).one_or_none()
        if row is None or ctx.credential_attempt_id is not None:
            raise PermissionDeniedError(
                f"attempt {request.attempt_id}: not an attempt claimed by agent {owner}; "
                "expected this agent token's own attempt; report only processes it started"
            )
        if row.status in {AttemptStatus.CLAIMED, AttemptStatus.RUNNING}:
            return AgentReply({"pending": True})
        if row.process_observed:
            return AgentReply()
        if not _ending_identity(row, request):
            raise PermissionDeniedError(
                f"attempt {request.attempt_id}: exit report carries no process identity; "
                "expected the recorded PID and birth; report the process this agent observed"
            )
        controls.observe_exit(
            conn,
            request.attempt_id,
            queries_ended=request.queries_ended,
            reason="agent observed its fenced process exit",
        )
    return AgentReply()


def _watermark(store: LocalTaskStore, task: TaskContext, request: AgentTask) -> object:
    """Admit a window or record a range under the same exact attempt credential."""
    if request.window is not None:
        from etl_craft.engine.repository.offsets import StoredOffset
        from etl_craft.engine.timestamp_windows import WindowDefinition
        from etl_craft.handlers.sql.spec import read_sql_task
        from etl_craft.handlers.sql.watermarks import source_pipelines

        spec = read_sql_task(task)
        if spec.watermark is None or not spec.bounded:
            raise UsageError(
                "agent window: expected the admitted bounded SQL task; report its range"
            )
        initial = spec.watermark.start
        definition = WindowDefinition(
            StoredOffset(initial.datatype, initial.stored()),
            source_pipelines(task.task_params),
            task.backfill,
        )
        if request.window != definition:
            raise UsageError(
                "agent window differs from the pinned reader definition; expected its configured "
                "start, sources and backfill mode; report the admitted task's window"
            )
        from etl_craft.execution.reconcile import settle_sources

        settle_sources(store.engine, store.config, definition.source_codes)
        return store.window(definition)
    store.watermark(
        required(request.watermark_from, "watermark_from"),
        required(request.watermark_to, "watermark_to"),
    )
    return None


def _erasure(ctx: OperationContext, task: TaskContext, target: str) -> ErasureReport:
    """Delete erased keys a Python script wrote to its admitted target, on the host."""
    from etl_craft.engine.run_definitions import for_run

    if task.handler != Handler.PYTHON:
        raise PermissionDeniedError(
            f"{task.pipeline_code}.{task.task_code}: handler={task.handler}; expected PYTHON; "
            "SQL actions filter erased keys as they write"
        )
    store = _store(ctx, task)
    holder = resource_locks.Holder(
        store.identity.holder_id, task.owner or "", ctx.actor, task.attempt_id
    )
    with for_run(ctx.engine, task.pipeline_run_id), resource_locks.holder_scope(holder):
        return store_erase_written(store, target)


def _alert_delivery(ctx: OperationContext, task: TaskContext, request: AgentTask) -> AgentReply:
    """Use the event ledger to resume a send interrupted before its final receipt."""
    from etl_craft.services.operations.alert_delivery import deliver

    return _external_report(ctx, request, lambda: deliver(ctx, task))


def _external_report(
    ctx: OperationContext, request: AgentTask, apply: Callable[[], object]
) -> AgentReply:
    """Record the handoff before running an effect outside the Engine DB."""
    key = receipt_key(ctx, f"{ActionName.AGENT_REPORT} {request.operation}", request)
    if key is None:
        return AgentReply(apply())
    with ctx.engine.begin() as conn:
        if (receipt := agent_receipts.read(conn, key)) is not None:
            return AgentReply(receipt.result["reply"])
        started = agent_receipts.read(conn, key, completed=False)
        if started is None:
            with ctx.engine.begin() as marker:
                agent_receipts.record(
                    marker, key, Receipt(request.attempt_id, None, {}), completed=False
                )
        result = apply()
        replay = {"reply": encode(result), "retried": started is not None}
        if started is not None and isinstance(result, ErasureReport):
            rows = sum(table.rows for table in result.tables)
            replay["retry_deleted_rows"] = rows
            logger.warning(
                "attempt %d: erasure request %s replayed after an uncertain commit; "
                "retry deleted %d row(s)",
                request.attempt_id,
                key.request_key,
                rows,
            )
        agent_receipts.record(conn, key, Receipt(request.attempt_id, None, replay))
    return AgentReply(result)
