"""Asking a run to rerun a task, forcing a task of an ended run, and ending the reopened run."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime

from sqlalchemy.engine import Connection, Engine

from etl_craft.config import ConnectorConfig
from etl_craft.core.actor import current_actor
from etl_craft.core.enums import InterventionAction, RunStatus
from etl_craft.core.errors import RunStateError
from etl_craft.core.graph import TaskRunState
from etl_craft.core.log import log_context
from etl_craft.engine import controls, runlog, standing_pauses, transitions
from etl_craft.engine.project_scope import configured_project
from etl_craft.engine.repository import intervention_rows as record
from etl_craft.engine.repository.pipelines import resolve_pipeline_id
from etl_craft.engine.repository.tasks import resolve_task_id
from etl_craft.engine.run_definitions import for_run
from etl_craft.engine.run_scopes import check_task
from etl_craft.engine.transition_guards import reopen_status
from etl_craft.execution.attempt_types import ChildOptions
from etl_craft.execution.interventions import check_override, pause_for_selection, reset_skipped
from etl_craft.execution.recovery_preview import RecoveryPreview, plan_tasks
from etl_craft.execution.run_finish import finalize
from etl_craft.execution.run_start import load_pipeline
from etl_craft.execution.run_types import PipelineOutcome, PipelineRun, RunHooks, default_hooks
from etl_craft.execution.runner import run_task

logger = logging.getLogger(__name__)


def _rerun_scope(
    conn: Connection, pipeline_code: str, task_code: str, selector: runlog.RunSelector
) -> tuple[PipelineRun, int, str]:
    pipeline_id = resolve_pipeline_id(conn, pipeline_code)
    selected = runlog.select_run(conn, pipeline_id, selector)
    run_id = selected.pipeline_run_id
    with for_run(conn, run_id):
        task_id = resolve_task_id(conn, pipeline_id, task_code)
        check_task(conn, run_id, task_id)
        detail, graph, codes = load_pipeline(conn, pipeline_id, run_id=run_id)
    run = PipelineRun(pipeline_code, pipeline_id, run_id, graph, codes, detail.sla_in_hours)
    return run, task_id, selected.status


def _checked_scope(
    conn: Connection, pipeline_code: str, task_code: str, selector: runlog.RunSelector
) -> tuple[PipelineRun, int, str, dict[int, TaskRunState]]:
    """Select the run and task, refusing a paused pipeline or task and a task already running."""
    run, task_id, run_status = _rerun_scope(conn, pipeline_code, task_code, selector)
    run_id = run.pipeline_run_id
    pause = pause_for_selection(conn, run.pipeline_id, runlog.RunSelector(run_id=run_id))
    if pause is not None:
        raise RunStateError(
            f"{task_code}: {pipeline_code} is {pause.describe()}; nothing started or "
            f"recorded. `etl-craft resume --pipeline-code {pipeline_code}` lets it run again"
        )
    pauses = standing_pauses.effects(conn, run.pipeline_id, run_id, datetime.now(UTC))
    if task_id in pauses:
        raise RunStateError(pauses[task_id].describe())
    state = runlog.fetch_run_state(conn, run_id, run.graph.task_ids)
    if task_id in state and state[task_id].status == RunStatus.IN_PROGRESS:
        raise RunStateError(
            f"{task_code}: already IN-PROGRESS under pipeline_run_id={run_id}; not "
            "starting it twice"
        )
    if run_status != RunStatus.IN_PROGRESS:
        reopen_status(conn, run_id, None)
    controls.check_dispatch(conn, controls.DispatchScope(run.pipeline_id, run_id, task_id))
    return run, task_id, run_status, state


@configured_project
def preview_rerun(
    engine: Engine,
    config: ConnectorConfig,
    pipeline_code: str,
    task_code: str,
    *,
    selector: runlog.RunSelector,
    with_downstream: bool,
) -> RecoveryPreview:
    """Read the same pinned rerun scope without binding or starting an attempt."""
    with engine.connect() as conn:
        run, task_id, _, state = _checked_scope(conn, pipeline_code, task_code, selector)
        return plan_tasks(
            run.graph, run.task_codes, state, selected=task_id, downstream=with_downstream
        )


@configured_project
def prepare_rerun(
    engine: Engine,
    config: ConnectorConfig,
    pipeline_code: str,
    task_code: str,
    reason: str,
    *,
    with_downstream: bool = False,
    selector: runlog.RunSelector = runlog.ACTIVE_RUN,
) -> PipelineOutcome:
    """Ask the run to run ``task_code`` again: ``run --task-code --rerun``.

    Nothing runs here. In one transaction the run is reopened if it had ended, the tasks the
    engine skipped after the task are reset, and a RERUN request is recorded for the task and,
    with ``with_downstream``, for every task after it that has a row. Whoever drives the run
    (the controller, or ``run --run-id``) then runs them in dependency order, without checking
    the selected task's dependencies again; a task after it whose condition is no longer met
    keeps its row.
    """
    check_override(config, "`rerun`", reason)
    actor = current_actor()
    with engine.begin() as conn:
        run, task_id, run_status, _ = _checked_scope(conn, pipeline_code, task_code, selector)
        run_id = run.pipeline_run_id
        if run_status != RunStatus.IN_PROGRESS:
            transitions.reopen_run(conn, run_id, actor, reason=reason)
        after = run.graph.downstream_of(task_id)
        reset, kept = reset_skipped(conn, run.pipeline_id, run_id, reason, actor.name, only=after)
        requested = []
        for selected in [task_id, *(sorted(after) if with_downstream else [])]:
            status = runlog.fetch_task_run_status(conn, selected, run_id)
            if status is None:
                continue  # it has not run, so the run runs it anyway
            record.record_intervention(
                conn,
                pipeline_id=run.pipeline_id,
                pipeline_run_id=run_id,
                action=InterventionAction.RERUN,
                reason=reason,
                requested_by=actor.name,
                task_id=selected,
                from_status=status,
            )
            requested.append(run.task_codes[selected])
    message = (
        f"{pipeline_code}: pipeline_run_id={run_id} is IN-PROGRESS; "
        f"to run again: {', '.join(requested)}"
    )
    if reset:
        message += f"; reset to be decided again: {', '.join(reset)}"
    if kept:
        message += f"; kept SKIPPED: {', '.join(kept)}"
    logger.warning("%s (by %s: %s)", message, actor.name, reason)
    return PipelineOutcome(RunStatus.IN_PROGRESS, message, run_id)


@configured_project
def force_task(
    engine: Engine,
    config: ConnectorConfig,
    pipeline_code: str,
    task_code: str,
    *,
    child: ChildOptions | None = None,
    hooks: RunHooks | None = None,
    selector: runlog.RunSelector = runlog.ACTIVE_RUN,
) -> PipelineOutcome:
    """Run ``task_code`` past its checks: ``run --task-code --force``.

    Under the pipeline's active run the task just runs. A run that had ended is reopened for
    it and then ended again from its tasks' statuses, so a forced task that fails leaves the
    run ``FAILED``.
    """
    with engine.connect() as conn:
        pipeline_id = resolve_pipeline_id(conn, pipeline_code)
        selected = runlog.select_run(conn, pipeline_id, selector)
    selector = runlog.RunSelector(run_id=selected.pipeline_run_id)
    outcome = run_task(
        engine, config, pipeline_code, task_code, force=True, child=child, selector=selector
    )
    with engine.connect() as conn:
        run_id = selected.pipeline_run_id
        if outcome.reopened is None:
            return PipelineOutcome(outcome.status, outcome.message, run_id)
        detail, graph, task_codes = load_pipeline(conn, pipeline_id, run_id=run_id)
    return _end_reopened(
        engine,
        PipelineRun(pipeline_code, pipeline_id, run_id, graph, task_codes, detail.sla_in_hours),
        hooks or default_hooks(config, engine),
        f"forced: {outcome.message}",
    )


def _end_reopened(
    engine: Engine, run: PipelineRun, hooks: RunHooks, summary: str
) -> PipelineOutcome:
    """End again a run reopened to run some of its tasks, or keep it open for the rest.

    A task with no row under the run has yet to run, so the run stays ``IN-PROGRESS`` for
    ``run --pipeline-code`` to resume it.
    """
    with engine.connect() as conn:
        rows = runlog.fetch_run_state(conn, run.pipeline_run_id, list(run.graph.task_ids))
    not_run = sorted(run.task_codes[t] for t in run.graph.task_ids if t not in rows)
    if not_run:
        message = (
            f"{run.pipeline_code}: pipeline_run_id={run.pipeline_run_id} "
            f"stays IN-PROGRESS ({summary}); "
            f"{len(not_run)} task(s) still need to run: {', '.join(not_run)}. "
            f"`etl-craft run --pipeline-code {run.pipeline_code}` runs them"
        )
        logger.warning("%s", message)
        return PipelineOutcome(RunStatus.IN_PROGRESS, message, run.pipeline_run_id)
    with log_context(pipeline=run.pipeline_code, pipeline_run_id=run.pipeline_run_id):
        ended = finalize(engine, run, hooks)
    return replace(ended, message=f"{ended.message} ({summary})")
