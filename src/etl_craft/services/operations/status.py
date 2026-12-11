"""Read execution snapshots and explain them without admitting work or changing history."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import ClassVar

from sqlalchemy.engine import Connection, RowMapping

from etl_craft.core.conditions import (
    Facts,
    Reading,
    Scope,
    describe,
    edge_kind,
    holds_for,
    parse,
    pipeline_edge_kind,
)
from etl_craft.core.enums import (
    ADMITTED_OUTCOMES,
    TERMINAL_STATUSES,
    ActiveRuns,
    AttemptStatus,
    DeploymentTopology,
    EdgeKind,
    GatePolicy,
    Handler,
    RunStatus,
    WaitKind,
)
from etl_craft.core.graph import (
    CrossFacts,
    DependencyGraph,
    RunState,
    TaskNode,
    TaskRunState,
    build_graph,
)
from etl_craft.core.time import as_utc, elapsed_seconds
from etl_craft.engine import controls, runlog, standing_pauses
from etl_craft.engine.connection import read_snapshot
from etl_craft.engine.placement import QUEUE_AGING
from etl_craft.engine.queries import statement
from etl_craft.engine.repository import trackers
from etl_craft.engine.repository.dependencies import (
    fetch_cross_pipeline_task_edges,
    fetch_pipeline_dependency_edges,
    fetch_pipeline_graph,
)
from etl_craft.engine.repository.pipelines import (
    fetch_pipeline_detail,
    resolve_pipeline_id,
    tagged_pipelines,
)
from etl_craft.engine.repository.tasks import resolve_task_id
from etl_craft.engine.standing_pauses import TaskPause
from etl_craft.execution.gates import bind_pipeline, fresh
from etl_craft.services.operations.agents import AgentsView, list_agents
from etl_craft.services.operations.alert_outcome import AlertState, AlertTask, alert_state
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.models import AttemptView, PipelineView, RunView, TaskRunView
from etl_craft.services.operations.permissions import visible_codes, visible_dependents
from etl_craft.services.operations.requests import NoInput, RunFilter, RunSelection, TaskSelection
from etl_craft.services.operations.snapshots import (
    pipeline_view,
    run_view,
    task_run_view,
    timestamp,
)


@dataclass(frozen=True)
class DependencyView:
    """One dependency's observed state or recorded admission decision."""

    upstream: str
    kind: str
    status: str | None
    met: bool
    reason: str
    task_dependency_id: int | None = None
    selected_pipeline_run_id: int | None = None
    selected_task_run_id: int | None = None
    selected_revision: int | None = None
    recorded: bool = False
    pipeline_dependency_id: int | None = None

    selected_run_label: str = ""
    selected_task_run_label: str = ""


@dataclass(frozen=True)
class GateWaitView:
    """A persisted dependency or event wait."""

    task_id: int | None
    first_check_at: datetime
    next_check_at: datetime | None
    looks: int
    wait_until: datetime | None
    wait_kind: WaitKind = WaitKind.DEPENDENCY
    probe_error: str | None = None


@dataclass(frozen=True)
class TaskSnapshot:
    """All inputs to a task explanation captured under one database snapshot."""

    pipeline: PipelineView
    run: RunView
    task_id: int
    task_code: str
    task: TaskRunView | None
    run_condition: str
    condition_met: bool | None
    dependencies: tuple[DependencyView, ...]
    pipeline_dependencies: tuple[DependencyView, ...]
    gate_waits: tuple[GateWaitView, ...]
    unsatisfiable: bool
    now: datetime
    blocked_by_failure: bool = False
    standing_pause: TaskPause | None = None
    permits_paused: bool = False


@dataclass(frozen=True)
class Explanation:
    """A task's observed state and the change needed before it can run."""

    SCHEMA: ClassVar[str] = "etl-craft/explanation/1"
    pipeline: PipelineView
    run: RunView
    task_id: int
    task_code: str
    task: TaskRunView | None
    run_condition: str
    condition_met: bool | None
    dependencies: tuple[DependencyView, ...]
    pipeline_dependencies: tuple[DependencyView, ...]
    gate_waits: tuple[GateWaitView, ...]
    retry_at: datetime | None
    state: str
    next_action: str
    dependents: tuple[str, ...] = ()
    standing_pause: TaskPause | None = None
    retry_on: str | None = None
    retry_source: str | None = None
    aged_at: datetime | None = None
    """When a queued attempt aged: claims take it ahead of newer, higher-priority work."""
    alert: AlertState | None = None
    """An alert task's outcome for the run: sent, failed, sending, skipped or waiting."""


def _pause_action(snapshot: TaskSnapshot) -> str | None:
    """Explain only dispatch that is paused, not an already running attempt."""
    task = snapshot.task
    if task is not None and any(
        a.status in {AttemptStatus.CLAIMED, AttemptStatus.RUNNING} for a in task.attempts
    ):
        return None
    pause = snapshot.pipeline.paused
    if pause is not None and pause.active_runs == ActiveRuns.DRAIN and not snapshot.permits_paused:
        return "Resume the pipeline or replace DRAIN with FINISH before dispatching this task."
    if snapshot.standing_pause is not None:
        return (
            f"Standing pause {snapshot.standing_pause.pause_id} supplies "
            f"{snapshot.standing_pause.outcome}; no attempt is dispatched."
        )
    return None


def explain(snapshot: TaskSnapshot) -> Explanation:
    """Explain a captured state with no database calls, clock reads or mutations."""
    task = snapshot.task
    last = task.attempts[-1] if task is not None and task.attempts else None
    retry_at = last.not_before if last is not None and last.status == AttemptStatus.QUEUED else None
    unmet = [d for d in snapshot.dependencies if not d.met]
    if task is not None and task.status in {RunStatus.SUCCESS, RunStatus.SKIPPED}:
        state, action = task.status.lower(), "No work is needed; this task is already settled."
    elif pause_action := _pause_action(snapshot):
        state, action = "paused", pause_action
    elif retry_at is not None:
        state = "retry scheduled"
        action = f"The supervisor can claim the retry at {retry_at.isoformat()}."
        if retry_at <= snapshot.now:
            action = "The retry is due; an available supervisor can claim it."
        action = _queued_reason(task) or action
    elif task is not None and task.status == RunStatus.IN_PROGRESS:
        state, action = _active_state(snapshot)
    elif snapshot.unsatisfiable:
        state, action = (
            "unsatisfiable",
            "Repair the upstream outcome or dependency before rerunning.",
        )
    elif snapshot.blocked_by_failure or (
        snapshot.condition_met is not True and any(d.status == RunStatus.FAILED for d in unmet)
    ):
        state, action = (
            "blocked by failure",
            "Repair or retry the failed upstream to satisfy the dependencies.",
        )
    elif any(w.wait_kind == WaitKind.EVENT and w.next_check_at for w in snapshot.gate_waits):
        state, action = "waiting on an event", "Wait for the configured file or warehouse row."
        action = next((w.probe_error for w in snapshot.gate_waits if w.probe_error), action)
    elif (
        snapshot.condition_met is not True
        or any(w.next_check_at for w in snapshot.gate_waits)
        or any(not d.met for d in snapshot.pipeline_dependencies)
    ):
        state, action = (
            "waiting on a gate",
            "Wait for enough upstream dependencies to be satisfied.",
        )
    elif task is not None and task.status == RunStatus.FAILED:
        state, action = "failed", "Correct the recorded error before retrying this task."
    elif snapshot.run.status not in {RunStatus.QUEUED, RunStatus.IN_PROGRESS}:
        state, action = "run ended", "Explicitly reopen or rerun the selected ended run."
    else:
        state, action = "not run", "An available supervisor can start this ready task."
    aged_at = _aged_at(last, snapshot.now)
    action = _with_aging(item_action(task, action), aged_at)
    return Explanation(
        snapshot.pipeline,
        snapshot.run,
        snapshot.task_id,
        snapshot.task_code,
        task,
        snapshot.run_condition,
        snapshot.condition_met,
        snapshot.dependencies,
        snapshot.pipeline_dependencies,
        snapshot.gate_waits,
        retry_at,
        state,
        action,
        standing_pause=snapshot.standing_pause,
        aged_at=aged_at,
    )


def _with_aging(action: str, aged_at: datetime | None) -> str:
    """Add when an aged attempt started to be claimed ahead of newer work."""
    if aged_at is None:
        return action
    return (
        f"{action} It has waited {QUEUE_AGING.seconds // 60} minutes or more, so claims take "
        f"it ahead of newer work (since {aged_at:%H:%M} UTC)."
    )


def _aged_at(last: AttemptView | None, now: datetime) -> datetime | None:
    """Return when a queued attempt aged, or ``None`` when it has not."""
    if last is None or last.status != AttemptStatus.QUEUED or last.queued_at is None:
        return None
    aged = as_utc(last.queued_at) + QUEUE_AGING
    return aged if aged <= now else None


def _queued_reason(task: TaskRunView | None) -> str | None:
    if task is not None and task.attempts:
        last = task.attempts[-1]
        if last.status == AttemptStatus.QUEUED:
            return last.error_message
    return None


def _active_state(snapshot: TaskSnapshot) -> tuple[str, str]:
    task = snapshot.task
    assert task is not None
    if task.attempts and task.attempts[-1].status == AttemptStatus.QUEUED:
        return "queued", _queued_reason(task) or "Wait for capacity to claim this queued attempt."
    if task.child_run_ids and any(
        w.wait_kind == WaitKind.PIPELINE_RUN and w.next_check_at for w in snapshot.gate_waits
    ):
        return "waiting on child", (
            f"Wait for child pipeline_run_id(s)={task.child_run_ids}; "
            "the controller owns this wait."
        )
    return "running", "Wait for the current attempt to finish."


@dataclass(frozen=True)
class TaskStatusView:
    """A configured task's summary and its explanation under the selected run."""

    task_id: int
    task_code: str
    status: str | None
    attempts: int
    rows_written: int | None
    reject_count: int | None
    duplicate_count: int | None
    duration_seconds: float | None
    error: str | None
    explanation: Explanation


@dataclass(frozen=True)
class StatusView:
    """A run's header and every active configured task, including tasks not run."""

    SCHEMA: ClassVar[str] = "etl-craft/status/1"
    pipeline: PipelineView
    run: RunView
    duration_seconds: float | None
    tasks: tuple[TaskStatusView, ...]
    blocked_by_failures: tuple[str, ...]
    agents: AgentsView | None = None


def _snapshots(
    conn: Connection,
    pipeline_id: int,
    selector: runlog.RunSelector,
    policy: GatePolicy,
    task_code: str | None = None,
    ctx: OperationContext | None = None,
) -> list[TaskSnapshot]:
    from etl_craft.engine.run_definitions import for_run

    selected = runlog.select_run(conn, pipeline_id, selector)
    with for_run(conn, selected.pipeline_run_id):
        return _admitted_snapshots(
            conn, pipeline_id, selected.pipeline_run_id, policy, task_code, ctx
        )


def _gate_decisions(conn: Connection, run_id: int) -> Sequence[RowMapping]:
    return (
        conn.execute(
            statement(conn, "inspection_gate_decisions"),
            {"pipeline_run_id": run_id},
        )
        .mappings()
        .all()
    )


def _gate_waits(conn: Connection, run_id: int) -> tuple[GateWaitView, ...]:
    return tuple(
        GateWaitView(
            r.task_id,
            as_utc(r.first_check_at),
            timestamp(r.next_check_at),
            r.looks,
            timestamp(r.wait_until),
            WaitKind(r.wait_kind),
            json.loads(r.observations or "{}").get("probe_error"),
        )
        for r in conn.execute(statement(conn, "inspection_gate_waits"), {"pipeline_run_id": run_id})
    )


def _admitted_snapshots(
    conn: Connection,
    pipeline_id: int,
    run_id: int,
    policy: GatePolicy,
    task_code: str | None,
    ctx: OperationContext | None,
) -> list[TaskSnapshot]:
    """Explain the admitted graph against live outcomes and operator controls."""
    if task_code is not None:
        resolve_task_id(conn, pipeline_id, task_code)
    run = run_view(conn, pipeline_id, run_id)
    pipeline = pipeline_view(conn, pipeline_id)
    data = fetch_pipeline_graph(conn, pipeline_id)
    graph = build_graph(data.tasks, data.same_pipeline_edges)
    state = runlog.fetch_run_state(conn, run.pipeline_run_id, graph.task_ids)
    impossible = set(graph.unsatisfiable(state))
    failed_blocks = set(graph.unsatisfiable(state, failures_final=True)) - impossible
    definitions = conn.execute(
        statement(conn, "pipeline_steps"),
        {"pipeline_id": pipeline_id, "run_id": run.pipeline_run_id},
    ).all()
    codes = {r.task_id: r.task_code for r in definitions}
    decisions = _gate_decisions(conn, run.pipeline_run_id)
    recorded_conditions = {
        row["task_id"]: row["result"] in ADMITTED_OUTCOMES
        for row in decisions
        if row["condition_text"] is not None
    }
    waits = _gate_waits(conn, run.pipeline_run_id)
    now = datetime.now(UTC)
    pipeline_dependencies = _pipeline_dependencies(conn, pipeline_id, run, policy, decisions, now)
    snapshots = []
    effects = standing_pauses.effects(conn, pipeline_id, run_id, now)
    permits_paused = controls.permits_paused(conn, run_id)
    for definition in definitions:
        if task_code is not None and definition.task_code != task_code:
            continue
        task = task_run_view(
            conn,
            pipeline_id,
            pipeline_run_id=run.pipeline_run_id,
            task_id=definition.task_id,
            ctx=ctx,
        )
        dependencies, cross_facts = _dependencies(
            conn, graph, state, codes, definition.task_id, task, decisions, policy, run.backfill
        )
        snapshots.append(
            TaskSnapshot(
                pipeline,
                run,
                definition.task_id,
                definition.task_code,
                task,
                definition.run_condition or "",
                recorded_conditions[definition.task_id]
                if definition.task_id in recorded_conditions
                else _condition_met(
                    graph,
                    definition.task_id,
                    state,
                    cross_facts,
                    GatePolicy.ENFORCE if run.backfill else policy,
                    dependencies,
                ),
                dependencies,
                tuple(pipeline_dependencies),
                tuple(w for w in waits if w.task_id in (None, definition.task_id)),
                definition.task_id in impossible,
                now,
                definition.task_id in failed_blocks,
                effects.get(definition.task_id),
                permits_paused,
            )
        )
    order = {task: index for index, task in enumerate(t for wave in graph.waves() for t in wave)}
    return sorted(snapshots, key=lambda snapshot: order[snapshot.task_id])


def _pipeline_dependencies(
    conn: Connection,
    pipeline_id: int,
    run: RunView,
    policy: GatePolicy,
    decisions: Sequence[RowMapping],
    now: datetime,
) -> list[DependencyView]:
    """Explain recorded admission choices or the next eligible upstream outcome."""
    views = []
    rule = fetch_pipeline_detail(conn, pipeline_id).start_condition
    condition = parse(rule, Scope.PIPELINE) if rule and rule.strip() else None
    for edge in fetch_pipeline_dependency_edges(conn, pipeline_id):
        label = edge.depends_on_pipeline_code
        qualified = ".".join(edge.qualified_name)
        kind = pipeline_edge_kind(rule, label, qualified)
        recorded = next(
            (
                d
                for d in reversed(decisions)
                if d["pipeline_dependency_id"] == edge.pipeline_dependency_id
            ),
            None,
        )
        if recorded is not None:
            view = DependencyView(
                label,
                kind,
                recorded["upstream_status"],
                recorded["result"] in ADMITTED_OUTCOMES,
                recorded["reason"],
                selected_pipeline_run_id=recorded["selected_pipeline_run_id"],
                selected_revision=recorded["selected_revision"],
                recorded=True,
            )
        else:
            upstream = None
            if policy == GatePolicy.OFF:
                met, status, reason = True, None, "Dependency gates are off."
            else:
                bound: Facts | None
                if run.backfill:
                    bound, reason = Facts.delivered(), "Backfill assumes delivery."
                else:
                    upstream, bound, reason = bind_pipeline(conn, edge, now)
                status = (
                    upstream.status if upstream is not None else (bound.status if bound else None)
                )
                name = tuple(label.split("."))
                if condition is not None and name not in {ref.parts for ref in condition.refs}:
                    name = edge.qualified_name
                reading = Reading()
                truth = condition is not None and holds_for(
                    condition, name, dict.fromkeys(condition.refs, bound).get, reading
                )
                if reading.values:
                    reason = f"{reason}; {describe(reading)}"
                met = truth is True
                if truth is False and policy == GatePolicy.WARN:
                    met, reason = True, f"Start condition is bypassed under warn policy: {reason}"
            view = DependencyView(
                label,
                kind,
                status,
                met,
                reason,
                selected_pipeline_run_id=upstream.pipeline_run_id
                if isinstance(upstream, trackers.FinishedRun)
                else None,
                selected_revision=upstream.revision
                if isinstance(upstream, trackers.FinishedRun)
                else None,
            )
        views.append(replace(view, pipeline_dependency_id=edge.pipeline_dependency_id))
    return views


def _condition_met(
    graph: DependencyGraph,
    task_id: int,
    state: RunState,
    cross: CrossFacts,
    policy: GatePolicy,
    dependencies: tuple[DependencyView, ...],
) -> bool | None:
    local = graph.evaluate(task_id, state)
    if local is False:
        return False
    if (
        policy != GatePolicy.ENFORCE
        and graph.node(task_id).cross
        and all(edge.met for edge in dependencies if edge.task_dependency_id is not None)
    ):
        return True
    return graph.evaluate(task_id, state, cross)


def _dependencies(
    conn: Connection,
    graph: DependencyGraph,
    state: RunState,
    codes: dict[int, str],
    task_id: int,
    task: TaskRunView | None,
    decisions: Sequence[RowMapping],
    policy: GatePolicy,
    backfill: bool,
) -> tuple[tuple[DependencyView, ...], CrossFacts]:
    node = graph.node(task_id)
    found = []
    for edge in graph.dependencies_of(task_id):
        upstream = state.get(edge.depends_on_task_id, TaskRunState())
        name = next(n for n, t in node.upstream.items() if t == edge.depends_on_task_id)
        settled = upstream.status in TERMINAL_STATUSES
        met = (
            node.condition is not None and settled and condition_holds(node, name, upstream.facts())
        )
        found.append(
            DependencyView(
                codes[edge.depends_on_task_id],
                _kind(node, name),
                upstream.status,
                met,
                "The condition's tests of this task hold."
                if met
                else "The condition's tests of this task do not hold yet.",
            )
        )
    last_id = task.attempts[-1].attempt_id if task is not None and task.attempts else None
    cross, facts = _cross_dependencies(conn, node, decisions, policy, backfill, last_id)
    return (*found, *cross), facts


def _cross_dependencies(
    conn: Connection,
    node: TaskNode,
    decisions: Sequence[RowMapping],
    policy: GatePolicy,
    backfill: bool,
    last_id: int | None,
) -> tuple[tuple[DependencyView, ...], CrossFacts]:
    found = []
    facts: dict[int, Facts | None] = {}
    for cross in fetch_cross_pipeline_task_edges(conn, node.task_id):
        name = next(n for n, d in node.cross.items() if d == cross.task_dependency_id)
        kind = _kind(node, name)
        recorded = [
            d
            for d in decisions
            if d["task_dependency_id"] == cross.task_dependency_id and d["attempt_id"] == last_id
        ]
        if recorded:
            d = recorded[-1]
            found.append(
                DependencyView(
                    cross.depends_on_label,
                    kind,
                    d["upstream_status"],
                    d["result"] in ADMITTED_OUTCOMES,
                    d["reason"],
                    cross.task_dependency_id,
                    d["selected_pipeline_run_id"],
                    d["selected_task_run_id"],
                    d["selected_revision"],
                    True,
                )
            )
            continue
        upstream_run = trackers.fetch_latest_finished_task_run(conn, cross.depends_on_task_id)
        consumed = trackers.fetch_task_last_consumed(conn, cross.task_dependency_id)
        admitted, reason = fresh(upstream_run, consumed, consume_repairs=cross.consume_repairs)
        latest = trackers.fetch_latest_task_run(conn, cross.depends_on_task_id)
        bound = None if admitted is None else runlog.fetch_task_run_facts(conn, admitted)
        bound_facts = None if bound is None else bound.facts()
        met = bound_facts is not None and condition_holds(node, name, bound_facts)
        status = upstream_run.status if upstream_run is not None else None
        if backfill:
            bound_facts = Facts.delivered()
            met = condition_holds(node, name, bound_facts)
            reason = (
                "A backfill assumes this upstream delivered."
                if met
                else "A backfill assumes delivery only; this test needs more."
            )
            upstream_run, status = None, None
        elif policy == GatePolicy.OFF:
            bound_facts = None
            met, reason = True, "Dependency gates are off."
        elif latest is not None and latest.status == RunStatus.IN_PROGRESS:
            bound_facts = None
            met, status, upstream_run = False, latest.status, None
            reason = "Wait for the running upstream task to finish."
        elif not met and policy == GatePolicy.WARN:
            met, reason = True, f"Dependency is bypassed under warn policy: {reason}"
        facts[cross.task_dependency_id] = bound_facts
        found.append(
            DependencyView(
                cross.depends_on_label,
                kind,
                status,
                met,
                reason,
                cross.task_dependency_id,
                upstream_run.pipeline_run_id if upstream_run is not None else None,
                upstream_run.run_id if upstream_run is not None else None,
                upstream_run.revision if upstream_run is not None else None,
            )
        )
    return tuple(found), facts


def _kind(node: TaskNode, name: tuple[str, ...]) -> str:
    return EdgeKind.CONDITION if node.condition is None else edge_kind(node.condition, name)


def condition_holds(node: TaskNode, name: tuple[str, ...], facts: Facts) -> bool:
    """Whether every test ``node``'s condition makes of one upstream holds on ``facts``."""
    assert node.condition is not None
    return holds_for(node.condition, name, lambda _ref: facts) is True


@dataclass(frozen=True)
class StatusListView:
    """Every non-terminal run across the matching active pipelines, by pipeline and run id."""

    SCHEMA: ClassVar[str] = "etl-craft/status-list/1"
    runs: tuple[StatusView, ...]
    agents: AgentsView | None = None


def pipeline_status(ctx: OperationContext, request: RunFilter) -> StatusView | StatusListView:
    """Inspect one selected run, or all current runs carrying every given tag."""
    assert not isinstance(request.run_id, str), "run reference must be resolved"
    if request.run_id is not None and request.pipeline_code is None:
        from etl_craft.services.operations.permissions import run_pipeline_code

        request = replace(request, pipeline_code=run_pipeline_code(ctx, request.run_id))
    if request.pipeline_code is not None and not request.tag:
        return _pipeline_status(
            ctx,
            RunSelection(
                pipeline_code=request.pipeline_code, run_id=request.run_id, run_key=request.run_key
            ),
        )
    with read_snapshot(ctx.engine) as conn:
        if request.pipeline_code is not None:
            resolve_pipeline_id(conn, request.pipeline_code)
        codes = visible_codes(conn, ctx, tagged_pipelines(conn, request.tag))
        selections = [
            RunSelection(pipeline_code=code, run_id=run.pipeline_run_id)
            for code, pipeline_id in codes.items()
            if request.pipeline_code is None or code == request.pipeline_code
            for run in runlog.run_candidates(conn, pipeline_id)
            if run.status in {RunStatus.QUEUED, RunStatus.IN_PROGRESS}
        ]
    if request.pipeline_code is not None and request.pipeline_code in codes:
        return _pipeline_status(
            ctx,
            RunSelection(
                pipeline_code=request.pipeline_code, run_id=request.run_id, run_key=request.run_key
            ),
        )
    return StatusListView(
        tuple(_pipeline_status(ctx, selection) for selection in selections), _agents(ctx)
    )


def _agents(ctx: OperationContext) -> AgentsView | None:
    """Use the same cluster resource view as doctor and the agents action."""
    return (
        list_agents(ctx, NoInput())
        if ctx.config.deployment == DeploymentTopology.CONTROLLER_AGENTS
        else None
    )


def _pipeline_status(ctx: OperationContext, request: RunSelection) -> StatusView:
    """Inspect an exact run; never reconcile or resolve it by recency."""
    pipeline_code, selector = request.pipeline_code, request.selector
    with read_snapshot(ctx.engine) as conn:
        pipeline_id = resolve_pipeline_id(conn, pipeline_code)
        snapshots = _snapshots(conn, pipeline_id, selector, ctx.config.dependency_gates)
        selected = runlog.select_run(conn, pipeline_id, selector)
        run = run_view(conn, pipeline_id, selected.pipeline_run_id)
        pipeline = pipeline_view(conn, pipeline_id)
    now = snapshots[0].now if snapshots else datetime.now(UTC)
    tasks = []
    for snapshot in snapshots:
        task = snapshot.task
        why = explain(snapshot)
        message = _queued_reason(task) or (task.error_message if task is not None else None)
        tasks.append(
            TaskStatusView(
                snapshot.task_id,
                snapshot.task_code,
                task.status if task is not None else None,
                task.attempt_count if task is not None else 0,
                task.rows_written if task is not None else None,
                task.reject_count if task is not None else None,
                task.duplicate_count if task is not None else None,
                elapsed_seconds(task.start_date, task.end_date or now)
                if task is not None
                else None,
                message.splitlines()[0] if message else None,
                why,
            )
        )
    return StatusView(
        pipeline,
        run,
        elapsed_seconds(run.start_date, run.end_date or now),
        tuple(tasks),
        tuple(t.task_code for t in tasks if t.explanation.state == "blocked by failure"),
        _agents(ctx),
    )


def explain_task(ctx: OperationContext, request: TaskSelection) -> Explanation:
    """Capture the selected task's state and explain it without modifying the run."""
    pipeline_code, task_code, selector = request.pipeline_code, request.task_code, request.selector
    with read_snapshot(ctx.engine) as conn:
        pipeline_id = resolve_pipeline_id(conn, pipeline_code)
        snapshots = _snapshots(
            conn, pipeline_id, selector, ctx.config.dependency_gates, task_code, ctx
        )
        dependents = visible_dependents(conn, ctx, pipeline_code)
        from etl_craft.engine.repository.tasks import (
            fetch_task_execution_detail,
            fetch_task_parameters,
        )
        from etl_craft.engine.run_definitions import for_run
        from etl_craft.execution.retries import task_retry_policy

        snapshot = snapshots[0]
        with for_run(conn, snapshot.run.pipeline_run_id):
            params = fetch_task_parameters(conn, snapshot.task_id)
            handler = fetch_task_execution_detail(conn, snapshot.task_id).handler
            policy = task_retry_policy(params, ctx.config, handler)
            alert = None
            if handler == Handler.ALERT:
                facts = AlertTask(snapshot.run, snapshot.task_id, snapshot.task, params)
                alert = alert_state(conn, facts, snapshot.run_condition)
    actual: str | None = policy.retry_on
    source = policy.source
    task = snapshots[0].task
    if task is not None and task.attempts and task.attempts[-1].retry_on is not None:
        captured = task.attempts[-1]
        actual = captured.retry_on
        if actual != policy.retry_on:
            origin = "parameter" if "parameter" in source else "default"
            source = f"{origin} recorded on attempt {captured.attempt_id}"
    return replace(
        explain(snapshots[0]),
        dependents=dependents,
        retry_on=actual,
        retry_source=source,
        alert=alert,
    )


def item_action(task: TaskRunView | None, action: str) -> str:
    """Prefix controls advice with the same persisted item counts as the other views."""
    return f"{task.item_progress}. {action}" if task is not None and task.item_progress else action
