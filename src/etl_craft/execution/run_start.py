"""Admitting and starting a pipeline run, and its skipped, paused and cancelled outcomes."""

from __future__ import annotations

import logging
from collections.abc import Callable, Generator
from dataclasses import dataclass
from datetime import date

from sqlalchemy.engine import Connection, Engine

from etl_craft.config import ConnectorConfig
from etl_craft.core.actor import SYSTEM_ACTOR, acting_as, current_actor
from etl_craft.core.enums import (
    FINISHED_RUN_STATUSES,
    InterventionAction,
    RunStatus,
    TriggerKind,
)
from etl_craft.core.errors import RunStateError, StaleTransitionError
from etl_craft.core.faults import fault_point
from etl_craft.core.graph import DependencyGraph, build_graph
from etl_craft.engine import run_scopes, runlog, standing_pauses, transitions
from etl_craft.engine.project_scope import configured_project
from etl_craft.engine.repository import trackers
from etl_craft.engine.repository.dependencies import PipelineGraphData, fetch_pipeline_graph
from etl_craft.engine.repository.intervention_rows import record_intervention
from etl_craft.engine.repository.pauses import Pause
from etl_craft.engine.repository.pipelines import (
    PipelineDetail,
    fetch_pipeline_detail,
    fetch_pipeline_handlers,
    resolve_pipeline_id,
)
from etl_craft.engine.repository.tasks import fetch_task_codes
from etl_craft.engine.run_definitions import for_admission, for_run
from etl_craft.execution.attempt_records import run_cancelled
from etl_craft.execution.connections import connection_steps
from etl_craft.execution.gates import (
    Clock,
    PipelineGateResult,
    check_pipeline_dependencies,
)
from etl_craft.execution.gates import (
    check_gate as check_gate_now,
)
from etl_craft.execution.interventions import (
    open_pause,
    record_change,
    record_gate_bypass,
)
from etl_craft.execution.reconcile import reconcile
from etl_craft.execution.run_types import PipelineOutcome, RunHooks, call_hook, default_hooks, drive

logger = logging.getLogger(__name__)


@configured_project
def init_pipeline_run(
    engine: Engine,
    config: ConnectorConfig,
    pipeline_code: str,
    *,
    clock: Clock | None = None,
    hooks: RunHooks | None = None,
    run_date: date | None = None,
    selector: runlog.RunSelector = runlog.ACTIVE_RUN,
) -> PipelineOutcome:
    """Start or resume a run for the controller, testing connections and pipeline gates.

    ``run_date`` is the date a new run runs as of. A refused gate records a skipped run.
    """
    paused = open_pause(engine, pipeline_code, selector=selector)
    if paused is not None:
        return paused_outcome(pipeline_code, paused)
    pipeline_id, _, config = prepare(engine, config, pipeline_code, selector=selector)
    hooks = hooks or default_hooks(config, engine)
    selected_clock = clock or Clock()
    pipeline_run_id, skip_reason = drive(
        start_steps(
            engine,
            config,
            pipeline_code,
            pipeline_id,
            selected_clock,
            StartOptions(
                check_gate=True,
                run_date=run_date,
                selector=selector,
                before_admission=hooks.before_admission,
                starts_tasks=False,
            ),
        ),
        selected_clock,
    )
    if skip_reason is not None:
        return skipped_run(pipeline_code, pipeline_run_id, skip_reason, hooks)
    ended = ended_run(engine, pipeline_code, pipeline_id, pipeline_run_id, hooks)
    if ended is not None:
        return ended
    return PipelineOutcome(
        RunStatus.IN_PROGRESS,
        f"{pipeline_code}: pipeline_run_id={pipeline_run_id} IN-PROGRESS",
        pipeline_run_id,
    )


def load_pipeline(
    conn: Connection,
    pipeline_id: int,
    *,
    detail: PipelineDetail | None = None,
    graph_data: PipelineGraphData | None = None,
    run_id: int | None = None,
) -> tuple[PipelineDetail, DependencyGraph, dict[int, str]]:
    """Load one pipeline's details, dependency graph and active task codes."""
    with for_run(conn, run_id):
        detail = (
            fetch_pipeline_detail(conn, pipeline_id)
            if run_id is not None
            else detail or fetch_pipeline_detail(conn, pipeline_id)
        )
        data = graph_data or fetch_pipeline_graph(conn, pipeline_id)
        scope = None if run_id is None else run_scopes.fetch_selection(conn, run_id)
        data = run_scopes.scheduled(data, scope)
        codes = {task.task_id: task.task_code or str(task.task_id) for task in data.tasks}
        return (
            detail,
            build_graph(data.tasks, data.same_pipeline_edges),
            {task.task_id: codes[task.task_id] for task in data.tasks},
        )


@configured_project
def prepare(
    engine: Engine,
    config: ConnectorConfig,
    pipeline_code: str,
    *,
    selector: runlog.RunSelector = runlog.ACTIVE_RUN,
) -> tuple[int, PipelineDetail, ConnectorConfig]:
    """Resolve the pipeline and the configuration its run uses."""
    with engine.connect() as conn:
        pipeline_id = resolve_pipeline_id(conn, pipeline_code)
        candidates = runlog.run_candidates(conn, pipeline_id)
        existing = selector.run_id is not None or any(
            r.run_key == selector.run_key
            if selector.run_key is not None
            else r.task_selection is None and r.status in {RunStatus.QUEUED, RunStatus.IN_PROGRESS}
            for r in candidates
        )
        run_id = (
            runlog.select_run(conn, pipeline_id, selector).pipeline_run_id if existing else None
        )
        definition_scope = (
            for_run(conn, run_id) if run_id is not None else for_admission(conn, pipeline_id)
        )
        with definition_scope as definition:
            detail = fetch_pipeline_detail(conn, pipeline_id)
        if run_id is None and definition is not None and definition.bundle_id is not None:
            from etl_craft.engine.bundles import Bundle

            config = Bundle.load(conn, definition.bundle_id).config(config)
    if run_id is not None:
        from etl_craft.execution.bundle_files import run_config

        config = run_config(engine, config, run_id)
    return pipeline_id, detail, config


@dataclass(frozen=True)
class StartOptions:
    """How ``start_steps`` admits and starts a run."""

    check_gate: bool
    run_date: date | None = None
    backfill: str | None = None
    selector: runlog.RunSelector = runlog.ACTIVE_RUN
    before_admission: Callable[[Connection, int], str | None] | None = None
    # Whoever starts the run's tasks waits for a warehouse that takes long to answer.
    starts_tasks: bool = True


def start_steps(
    engine: Engine,
    config: ConnectorConfig,
    pipeline_code: str,
    pipeline_id: int,
    clock: Clock,
    options: StartOptions,
) -> Generator[float, None, tuple[int, str | None]]:
    """Return the run to use and, when the gate refused a new one, why it was ``SKIPPED``.

    A new run runs as of ``run_date`` (today unless given). ``backfill``, the reason for a
    backfill, makes it a backfill run, which assumes delivery by other pipelines. A run in
    progress is resumed, unless it runs as of another date than ``run_date``. A gate
    ``Dependency_gates`` bypassed, or evaluated against assumed delivery, is recorded against the
    new run. The connections the run uses are tested first.
    """
    reconcile(engine, pipeline_id=pipeline_id)
    selected, kind = yield from _select_tested(engine, config, pipeline_code, pipeline_id, options)
    if selected is not None and kind is not None:
        return _resume_run(pipeline_code, selected.pipeline_run_id, kind, options)
    queued = selected.pipeline_run_id if selected is not None else None
    logical_date = (
        selected.run_date
        if selected is not None
        else (options.run_date or runlog.today(config.timezone))
    )
    reason = None
    decisions: tuple[trackers.GateDecision, ...] = ()
    bypassed: tuple[str, ...] = ()
    if options.check_gate and options.backfill is not None:
        with engine.connect() as conn, for_admission(conn, pipeline_id):
            backfill_gate = check_pipeline_dependencies(
                engine, pipeline_id, clock, config.dependency_gates, backfill=True
            )
        bypassed, decisions = backfill_gate.bypassed, backfill_gate.decisions
        if not backfill_gate.satisfied:
            reason = "; ".join(backfill_gate.reasons)
    elif options.check_gate:
        if queued is None:
            with engine.begin() as conn:
                standing_pauses.assert_admission(conn, pipeline_id)
                queued = transitions.create_run(
                    conn,
                    pipeline_id,
                    current_actor(),
                    run_date=logical_date,
                    run_key=options.selector.run_key,
                    status=RunStatus.QUEUED,
                )
        gate = yield from _wait_gate(engine, config, pipeline_id, queued, clock)
        if gate is None:
            return queued, None
        bypassed, decisions = gate.bypassed, gate.decisions
        if not gate.satisfied:
            reason = "; ".join(gate.reasons)
    with engine.begin() as conn:
        if _refuse_admission(conn, options, pipeline_id, queued):
            assert queued is not None
            return queued, None
        created = _admit_run(conn, pipeline_code, pipeline_id, queued, logical_date, options)
        if created is None:
            assert queued is not None
            return queued, None
        pipeline_run_id = created
        trackers.record_decisions(conn, pipeline_run_id, decisions)
        fault_point("pipeline.after_insert")
        if reason is not None and not transitions.end_run_if(
            conn, pipeline_run_id, RunStatus.IN_PROGRESS, RunStatus.SKIPPED
        ):
            raise RunStateError(
                f"{pipeline_code}: pipeline_run_id={pipeline_run_id} changed before it could "
                "be recorded SKIPPED; it is left as it is"
            )
    logger.info("%s: started pipeline_run_id=%d", pipeline_code, pipeline_run_id)
    if bypassed:
        record_gate_bypass(engine, pipeline_id, pipeline_run_id, config.dependency_gates, bypassed)
    if options.backfill is not None:
        _record_backfill(engine, pipeline_id, pipeline_run_id, logical_date, options.backfill)
    return pipeline_run_id, reason


def _select_tested(
    engine: Engine,
    config: ConnectorConfig,
    pipeline_code: str,
    pipeline_id: int,
    options: StartOptions,
) -> Generator[float, None, tuple[runlog.RunIdentity | None, runlog.RunKind | None]]:
    """Select the run to use once the connections its tasks need are tested."""
    selected, kind = _select_run(engine, pipeline_code, pipeline_id, options)
    with engine.connect() as conn:
        definition = (
            for_run(conn, selected.pipeline_run_id)
            if selected is not None
            else for_admission(conn, pipeline_id)
        )
        with definition:
            handlers = fetch_pipeline_handlers(conn, pipeline_id)
    yield from connection_steps(
        engine, config, pipeline_code, handlers, starts_tasks=options.starts_tasks
    )
    if selected is None:  # Another process may have started one while the warehouse was asked.
        return _select_run(engine, pipeline_code, pipeline_id, options)
    return selected, kind


def _record_backfill(
    engine: Engine, pipeline_id: int, run_id: int, logical_date: date, reason: str
) -> None:
    record_change(
        engine,
        pipeline_id=pipeline_id,
        pipeline_run_id=run_id,
        action=InterventionAction.GATE_BYPASS,
        reason=(
            f"backfill for {logical_date.isoformat()}: {reason}; "
            "upstream facts assume delivery, and nothing is consumed"
        ),
    )


def _select_run(
    engine: Engine, pipeline_code: str, pipeline_id: int, options: StartOptions
) -> tuple[runlog.RunIdentity | None, runlog.RunKind | None]:
    """Select a non-terminal run in one transaction."""
    with engine.begin() as conn:
        candidates = runlog.run_candidates(conn, pipeline_id)
        explicit = options.selector.run_id is not None or options.selector.run_key is not None
        selected = None
        if explicit:
            if options.selector.run_id is not None or any(
                r.run_key == options.selector.run_key for r in candidates
            ):
                selected = runlog.select_run(conn, pipeline_id, options.selector)
        elif any(
            r.task_selection is None and r.status in {RunStatus.QUEUED, RunStatus.IN_PROGRESS}
            for r in candidates
        ):
            selected = runlog.select_run(conn, pipeline_id)
        if selected is not None:
            if explicit and options.run_date is not None and selected.run_date != options.run_date:
                raise RunStateError(
                    f"{pipeline_code}: run_id={selected.pipeline_run_id} has run_date="
                    f"{selected.run_date}, not {options.run_date}; a run's date cannot change"
                )
            if selected.status not in {RunStatus.QUEUED, RunStatus.IN_PROGRESS}:
                raise RunStateError(
                    f"{pipeline_code}: run_id={selected.pipeline_run_id} is {selected.status}; "
                    "use `task_code` with `rerun` and a `reason`, or start a new run"
                )
            if selected.status == RunStatus.QUEUED:
                kind = None
            else:
                kind = runlog.fetch_run_kind(conn, selected.pipeline_run_id)
        else:
            kind = None
    return selected, kind


def _resume_run(
    pipeline_code: str, existing: int, kind: runlog.RunKind, options: StartOptions
) -> tuple[int, None]:
    """Validate the requested date and trigger against the existing run."""
    if kind.backfill and options.backfill is None:
        raise RunStateError(
            f"{pipeline_code} is running backfill run pipeline_run_id={existing} as of "
            f"{kind.run_date.isoformat()}; a scheduled run starts once it ends (or end it "
            f"with `etl-craft stop` or `abort --pipeline-code {pipeline_code} --reason ...`)"
        )
    if options.backfill is not None and not kind.backfill:
        raise RunStateError(
            f"{pipeline_code} has a scheduled run in progress (pipeline_run_id={existing}); "
            "a backfill never takes it over"
        )
    if options.run_date is not None and kind.run_date != options.run_date:
        raise RunStateError(
            f"{pipeline_code} has a run in progress (pipeline_run_id={existing}) as of "
            f"{kind.run_date.isoformat()}, not {options.run_date.isoformat()}; finish it with "
            f"`etl-craft run --pipeline-code {pipeline_code}`, or cancel it, first"
        )
    logger.info("%s: resuming pipeline_run_id=%d", pipeline_code, existing)
    return existing, None


def _wait_gate(
    engine: Engine, config: ConnectorConfig, pipeline_id: int, queued: int, clock: Clock
) -> Generator[float, None, PipelineGateResult | None]:
    """Yield gate deadlines without an agent, stopping if the queued run is cancelled."""
    from etl_craft.execution.bundle_files import run_config

    config = run_config(engine, config, queued)
    while True:
        if run_cancelled(engine, queued):
            return None
        result = check_gate_now(
            engine,
            queued,
            pipeline_id,
            clock=clock,
            policy=config.dependency_gates,
            wait_seconds=config.limits.gate_wait_minutes * 60,
        )
        if result.next_check_at is None:
            break
        yield max(0.0, (result.next_check_at - clock.now()).total_seconds())
    assert isinstance(result.check, PipelineGateResult)
    return result.check


def _admit_run(
    conn: Connection,
    pipeline_code: str,
    pipeline_id: int,
    queued: int | None,
    logical_date: date,
    options: StartOptions,
) -> int | None:
    """Admit or create the selected run; None when another process admitted or ended it first."""
    created: int | None
    if queued is None:
        standing_pauses.assert_admission(conn, pipeline_id)
    if queued is not None:
        try:
            transitions.admit_run(conn, queued, current_actor())
        except StaleTransitionError as error:
            if error.found_status != RunStatus.QUEUED:
                return None
            if error.winner_run_id is None:
                raise
            raise RunStateError(
                f"{pipeline_code}: another process started pipeline_run_id={error.winner_run_id}; "
                f"pipeline_run_id={queued} stays QUEUED; select it explicitly to resume"
            ) from error
        created = queued
    elif options.selector.run_key is not None:
        created = transitions.create_run(
            conn,
            pipeline_id,
            current_actor(),
            run_date=logical_date,
            run_key=options.selector.run_key,
            trigger_kind=TriggerKind.MANUAL,
        )
    else:
        try:
            created = transitions.create_run(
                conn,
                pipeline_id,
                current_actor(),
                run_date=logical_date,
                trigger_kind=(
                    TriggerKind.BACKFILL if options.backfill is not None else TriggerKind.MANUAL
                ),
            )
        except StaleTransitionError as error:
            other = error.winner_run_id
            raise RunStateError(
                f"{pipeline_code}: another process started pipeline_run_id={other} while this "
                "one was checking the pipeline's dependencies; that run is left as it is. See "
                f"`etl-craft history --pipeline-code {pipeline_code}`"
            ) from error
    return created


def skipped_run(
    pipeline_code: str, pipeline_run_id: int, reason: str, hooks: RunHooks
) -> PipelineOutcome:
    """Report a run its schedule skipped, and call the finalized hook."""
    outcome = PipelineOutcome(
        RunStatus.SKIPPED,
        f"{pipeline_code}: pipeline_run_id={pipeline_run_id} SKIPPED — {reason}",
        pipeline_run_id,
    )
    logger.warning("%s", outcome.message)
    call_hook("on_finalized", hooks.on_finalized, outcome)
    return outcome


def paused_outcome(pipeline_code: str, pause: Pause) -> PipelineOutcome:
    """Report a pipeline that started nothing because it is paused."""
    message = (
        f"{pipeline_code}: {pause.describe()}; nothing started. `etl-craft resume "
        f"--pipeline-code {pipeline_code}` lets it run again"
    )
    logger.warning("%s", message)
    return PipelineOutcome(RunStatus.SKIPPED, message, None)


def ended_run(
    engine: Engine, pipeline_code: str, pipeline_id: int, pipeline_run_id: int, hooks: RunHooks
) -> PipelineOutcome | None:
    """Report a run that ended before this process could drive it; None while it is active."""
    with engine.connect() as conn:
        status = runlog.fetch_pipeline_run_status(conn, pipeline_run_id)
        if status not in FINISHED_RUN_STATUSES:
            return None
        task_codes = fetch_task_codes(conn, pipeline_id)
    if status == RunStatus.CANCELLED:
        return cancelled_run(engine, pipeline_code, pipeline_run_id, task_codes, hooks)
    message = (
        f"{pipeline_code}: pipeline_run_id={pipeline_run_id} {status}; another process ended it"
    )
    logger.info("%s", message)
    return PipelineOutcome(RunStatus(status), message, pipeline_run_id)


def cancelled_run(
    engine: Engine,
    pipeline_code: str,
    pipeline_run_id: int,
    task_codes: dict[int, str],
    hooks: RunHooks,
) -> PipelineOutcome:
    """Report a run an operator cancelled; it already ended ``CANCELLED``."""
    with engine.connect() as conn:
        rows = runlog.fetch_run_state(conn, pipeline_run_id, list(task_codes))
    stopped = sorted(
        task_codes[task_id]
        for task_id, state in rows.items()
        if state.status == RunStatus.CANCELLED
    )
    message = f"{pipeline_code}: pipeline_run_id={pipeline_run_id} CANCELLED"
    if stopped:
        message += f"; stopped: {', '.join(stopped)}"
    outcome = PipelineOutcome(RunStatus.CANCELLED, message, pipeline_run_id)
    logger.warning("%s", message)
    call_hook("on_finalized", hooks.on_finalized, outcome)
    return outcome


def _refuse_admission(
    conn: Connection, options: StartOptions, pipeline_id: int, queued: int | None
) -> bool:
    """Cancel a queued run atomically when its admission check withdraws permission."""
    if queued is None or options.before_admission is None:
        return False
    refusal = options.before_admission(conn, queued)
    if refusal is None:
        return False
    with acting_as(SYSTEM_ACTOR):
        transitions.finish_run(conn, queued, RunStatus.CANCELLED, SYSTEM_ACTOR)
        record_intervention(
            conn,
            pipeline_id=pipeline_id,
            pipeline_run_id=queued,
            action=InterventionAction.CANCEL,
            reason=refusal,
            requested_by=SYSTEM_ACTOR.name,
            from_status=RunStatus.QUEUED,
            to_status=RunStatus.CANCELLED,
        )
    logger.error("pipeline_run_id=%s: %s", queued, refusal)
    return True
