"""Read canonical execution views without selecting runs by recency."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime

from sqlalchemy import Boolean, bindparam
from sqlalchemy.engine import Connection, RowMapping

from etl_craft.core.enums import (
    FAILED_ATTEMPT_STATUSES,
    AttemptStatus,
    EndingEvidenceKind,
    FailureClass,
    RunStatus,
    SlaStatus,
    TriggerKind,
    WaitKind,
    YesNo,
)
from etl_craft.core.error_anchors import ErrorEvent
from etl_craft.core.errors import RunStateError, UsageError
from etl_craft.core.failures import retry_reason
from etl_craft.core.restart import restart_note
from etl_craft.core.time import as_utc, busy_seconds
from etl_craft.engine.logs import LIVE_ATTEMPTS, LogAttempt
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.business_rules import fetch_rule_observations
from etl_craft.engine.repository.pauses import fetch_open_pause
from etl_craft.engine.repository.pipelines import fetch_pipeline_detail
from etl_craft.engine.repository.triggers import fetch_trigger_links
from etl_craft.engine.run_scopes import TaskSelection
from etl_craft.engine.runlog import as_date
from etl_craft.engine.schedule_ticks import parse_schedule_tick
from etl_craft.services.operations.attempt_log_stream import resolve_error
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.models import (
    AttemptError,
    AttemptView,
    GateWaitView,
    PipelineView,
    RunView,
    TaskRunView,
)


def timestamp(value: object) -> datetime | None:
    """Normalize nullable Engine DB timestamps to aware UTC instants."""
    return None if value is None else as_utc(value)


def pipeline_view(conn: Connection, pipeline_id: int) -> PipelineView:
    """Read one definition and its pause within the caller's snapshot."""
    from etl_craft.engine.repository.pauses import resumes
    from etl_craft.engine.standing_pauses import current

    detail = fetch_pipeline_detail(conn, pipeline_id)
    pause = fetch_open_pause(conn, pipeline_id)
    if pause is not None:
        pause = replace(
            pause, paused_at=as_utc(pause.paused_at), pipeline_code=detail.pipeline_code
        )
    return PipelineView(
        pipeline_id,
        detail.pipeline_code,
        detail.pipeline_name,
        detail.refresh_type,
        detail.run_schedule,
        detail.sla_in_hours,
        pause,
        tuple(detail.tags or ()),
        tuple(p for p in current(conn, pipeline_id) if p.active(datetime.now(UTC))),
        resumes(conn, pipeline_id)[:1],
        auto_restart_condition=detail.auto_restart_condition,
        restart_note=restart_note(detail.auto_restart_condition),
        description=detail.description,
        start_condition=detail.start_condition,
    )


def run_view(conn: Connection, pipeline_id: int, pipeline_run_id: int) -> RunView:
    """Read the exact run; a foreign pipeline's identity never matches."""
    row = conn.execute(
        statement(conn, "operation_run"),
        {"pipeline_id": pipeline_id, "pipeline_run_id": pipeline_run_id},
    ).one_or_none()
    if row is None:
        raise RunStateError(
            f"pipeline_id={pipeline_id}: no pipeline_run_id={pipeline_run_id}; "
            "select a run belonging to this pipeline"
        )
    from etl_craft.engine.run_overrides import recorded

    links = fetch_trigger_links(conn, [pipeline_run_id])
    parent = next((link for link in links if link.child_run_id == pipeline_run_id), None)
    return replace(
        with_event_waits(conn, [run_document(row._mapping)])[0],
        parameter_overrides=recorded(conn, pipeline_run_id),
        rules=fetch_rule_observations(conn, pipeline_id, pipeline_run_id),
        triggered_by_task_run_id=None if parent is None else parent.task_run_id,
        parent_run_id=None if parent is None else parent.parent_run_id,
        child_run_ids=tuple(
            link.child_run_id for link in links if link.parent_run_id == pipeline_run_id
        ),
    )


def gate_wait_document(row: RowMapping) -> GateWaitView:
    """Read a wait's observed timing and most recent probe failure."""
    return GateWaitView(
        row["task_id"],
        as_utc(row["first_check_at"]),
        timestamp(row["next_check_at"]),
        row["looks"],
        timestamp(row["wait_until"]),
        WaitKind(row["wait_kind"]),
        json.loads(row["observations"] or "{}").get("probe_error"),
        row.get("task_code"),
    )


def with_event_waits(conn: Connection, runs: Sequence[RunView]) -> tuple[RunView, ...]:
    """Give each run its event waits and its active time, read for all of them at once.

    A run is active while at least one of its attempts runs, so parallel tasks count once and
    the time between a failure and its recovery does not count. A wait lasts from its first
    check to its task's end. A wait or attempt that never ended (the run was stopped) lasts to
    the run's end, or to now while the run is active.
    """
    if not runs:
        return ()
    query = statement(conn, "run_times").bindparams(bindparam("run_ids", expanding=True))
    ends = {run.pipeline_run_id: run.end_date for run in runs}
    active = {
        run.pipeline_run_id
        for run in runs
        if run.status in (RunStatus.QUEUED, RunStatus.IN_PROGRESS)
    }
    pending: dict[int, list[GateWaitView]] = defaultdict(list)
    now = datetime.now(UTC)
    waited: dict[int, float] = {}
    spans: dict[int, list[tuple[datetime, datetime]]] = {}
    for row in conn.execute(query, {"run_ids": sorted(ends)}):
        if row.next_check_at is not None and row.pipeline_run_id in active:
            pending[row.pipeline_run_id].append(gate_wait_document(row._mapping))
        began = timestamp(row.began_at)
        if began is None:
            continue
        ended = max(began, timestamp(row.ended_at) or ends[row.pipeline_run_id] or now)
        if row.kind == WaitKind.EVENT:
            seconds = (ended - began).total_seconds()
            waited[row.pipeline_run_id] = waited.get(row.pipeline_run_id, 0.0) + seconds
        elif row.wait_kind is None:
            spans.setdefault(row.pipeline_run_id, []).append((began, ended))
    return tuple(
        replace(
            run,
            waited_seconds=waited.get(run.pipeline_run_id, 0.0),
            pending_waits=tuple(pending.get(run.pipeline_run_id, ())),
            active_seconds=busy_seconds(spans.get(run.pipeline_run_id, [])),
        )
        for run in runs
    )


def run_document(row: RowMapping) -> RunView:
    """Convert a stored run row into its public document."""
    values = dict(row)
    values["run_date"] = None if values["run_date"] is None else as_date(values["run_date"])
    values["start_date"] = timestamp(values["start_date"])
    values["end_date"] = timestamp(values["end_date"])
    values["backfill"] = values["backfill"] == YesNo.YES
    values["full_refresh"] = values.get("full_refresh", YesNo.NO) == YesNo.YES
    values["trigger_kind"] = TriggerKind(values["trigger_kind"])
    values["scheduled_for"] = parse_schedule_tick(
        str(values["run_key"]),
        run_id=int(values["pipeline_run_id"]),
        trigger_kind=values["trigger_kind"],
    )
    values["status"] = RunStatus(values["status"])
    sla = values["sla_status"]
    values["sla_status"] = None if sla is None else SlaStatus(sla)
    selection = values.pop("task_selection", None)
    if selection is not None:
        scope = TaskSelection.deserialize(selection)
        values["selected_task_ids"] = scope.task_ids
        values["ignore_dependencies"] = scope.ignore_dependencies
    values["exclusive_run"] = values.get("exclusive_run", YesNo.YES) == YesNo.YES
    values["newer_metadata_available"] = bool(values.get("newer_metadata_available", False))
    return RunView(**values)


def task_run_view(
    conn: Connection,
    pipeline_id: int,
    *,
    task_run_id: int | None = None,
    pipeline_run_id: int | None = None,
    task_id: int | None = None,
    ctx: OperationContext | None = None,
) -> TaskRunView | None:
    """Read a task run by its id or by an exact task and pipeline-run pair."""
    if task_run_id is None and (pipeline_run_id is None or task_id is None):
        raise UsageError(
            "task run inspection needs task_run_id or both pipeline_run_id and task_id; "
            "supply an exact execution identity"
        )
    row = conn.execute(
        statement(conn, "operation_task_run"),
        {
            "pipeline_id": pipeline_id,
            "task_run_id": task_run_id,
            "pipeline_run_id": pipeline_run_id,
            "task_id": task_id,
        },
    ).one_or_none()
    if row is None:
        return None
    return task_document(conn, row._mapping, ctx=ctx)


def task_document(
    conn: Connection, row: RowMapping, *, ctx: OperationContext | None = None
) -> TaskRunView:
    """Convert a task summary and its attempts into one public document."""
    from etl_craft.engine.repository.load_rules import fetch_task_run_load_rule_counts
    from etl_craft.engine.standing_pauses import applied

    values = dict(row)
    has_items = values.pop("has_items", False)
    has_table_rules = values.pop("has_table_rules", False)
    item_progress = None
    by_attempt = {}
    if has_items:
        from etl_craft.engine.items import attempt_summaries, summaries

        item_progress = str(summaries(conn, [values["task_run_id"]])[values["task_run_id"]])
        by_attempt = attempt_summaries(conn, values["task_run_id"])
    values["start_date"] = timestamp(values["start_date"])
    values["end_date"] = timestamp(values["end_date"])
    values["status"] = RunStatus(values["status"])
    attempts = []
    for attempt in conn.execute(
        statement(conn, "operation_attempts").columns(retryable=Boolean),
        {"task_run_id": values["task_run_id"]},
    ):
        attempts.append(attempt_document(attempt._mapping, ctx=ctx))
    lr_counts = fetch_task_run_load_rule_counts(conn, values["task_run_id"])
    attempts = [
        replace(
            a,
            item_progress=str(by_attempt[a.attempt_id])
            if a.attempt_id in by_attempt
            else a.item_progress,
            load_rule_counts=lr_counts.get(a.attempt_id, ()),
        )
        for a in attempts
    ]
    return TaskRunView(
        **values,
        standing_pause=applied(conn, row.pipeline_run_id, row.task_id),
        load_rule_counts=attempts[-1].load_rule_counts if attempts else (),
        rules=(
            tuple(
                r
                for r in fetch_rule_observations(conn, row.pipeline_id, row.pipeline_run_id)
                if r.task_run_id == row.task_run_id
            )
            if has_table_rules
            else ()
        ),
        attempts=tuple(attempts),
        item_progress=item_progress,
        child_run_ids=tuple(
            link.child_run_id
            for link in fetch_trigger_links(conn, [row.pipeline_run_id])
            if link.task_run_id == row.task_run_id
        ),
    )


def attempt_document(row: RowMapping, *, ctx: OperationContext | None = None) -> AttemptView:
    """Normalize the same attempt document for task inspection and direct API reads."""
    captured = dict(row)
    captured.pop("has_items", None)
    for key in (
        "lease_expires_at",
        "heartbeat_at",
        "queued_at",
        "claimed_at",
        "started_at",
        "ended_at",
        "not_before",
    ):
        captured[key] = timestamp(captured[key])
    for prefix in ("process", "query"):
        key = f"{prefix}_evidence_kind"
        if captured.get(key) is not None:
            captured[key] = EndingEvidenceKind(captured[key])
    captured["status"] = AttemptStatus(captured["status"])
    if captured["status"] in FAILED_ATTEMPT_STATUSES:
        captured["failure_class"] = FailureClass(captured["failure_class"])
        captured["retry_reason"] = retry_reason(
            captured["failure_class"],
            captured["failure_source"],
            captured["failure_code"],
            captured["retry_on"],
        )
    else:
        captured["failure_class"] = None
        captured["retry_reason"] = None
    lookup = LogAttempt(
        row.attempt_id,
        captured.pop("log_engine_id"),
        captured.pop("log_project_id"),
        row.pipeline_run_id,
        row.task_run_id,
        row.attempt_number,
        captured.pop("log_pipeline_code"),
        captured.pop("log_task_code"),
        captured["status"],
        row.owner_id,
        row.log_path,
        captured.pop("log_removed_at"),
    )
    initial = captured.pop("log_initial_chunk")
    first = _anchor(captured, "first")
    last = _anchor(captured, "last")
    if ctx is not None:
        first = None if first is None else resolve_error(ctx, lookup, first, initial)
        if last is not None:
            last = (
                first
                if first is not None and first.event.sequence == last.event.sequence
                else resolve_error(ctx, lookup, last, initial)
            )
    message = (
        f"First error was not recorded for attempt {row.attempt_number}. Open the raw log."
        if first is None and lookup.status not in LIVE_ATTEMPTS | {AttemptStatus.SUCCESS}
        else None
    )
    return AttemptView(**captured, first_error=first, last_error=last, first_error_message=message)


def _anchor(values: dict[str, object], prefix: str) -> AttemptError | None:
    key = f"{prefix}_"
    sequence = values.pop(key + "sequence")
    step = values.pop(key + "step")
    error_class = values.pop(key + "error_class")
    exit_name = values.pop(key + "exit_name")
    kind = values.pop(key + "class")
    offset = values.pop(key + "offset")
    line = values.pop(key + "line")
    if sequence is None:
        return None
    assert isinstance(sequence, int)
    assert step is None or isinstance(step, str)
    assert isinstance(error_class, str) and isinstance(exit_name, str) and isinstance(kind, str)
    assert offset is None or isinstance(offset, int)
    assert line is None or isinstance(line, int)
    return AttemptError(
        ErrorEvent(sequence, step, error_class, exit_name, FailureClass(kind)), offset, line
    )
