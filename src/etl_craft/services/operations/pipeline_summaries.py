"""Each pipeline's next scheduled run and newest runs, read for many pipelines at once."""

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime

from sqlalchemy.engine import Connection, RowMapping

from etl_craft.core.enums import RunStatus, SlaStatus, YesNo
from etl_craft.core.errors import EtlCraftError
from etl_craft.core.time import as_utc
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.validation import fetch_pipeline_edges
from etl_craft.engine.runlog import active_seconds_by_run
from etl_craft.engine.schedule_ticks import cursor, schedule
from etl_craft.services.operations.models import PipelineView, RecentRun

HORIZON_DAYS = 366
"""How far ahead a next scheduled run is looked for."""


def summarize(
    conn: Connection, views: Sequence[PipelineView], now: datetime, reparse_required: bool
) -> tuple[PipelineView, ...]:
    """Add the next scheduled run and the five newest runs to each view."""
    if not views:
        return ()
    recent: dict[int, list[RecentRun]] = {}
    for row in conn.execute(statement(conn, "pipeline_recent_runs")):
        recent.setdefault(row.pipeline_id, []).append(_recent_run(row._mapping))
    active = active_seconds_by_run(
        conn,
        {run.pipeline_run_id: run.end_date for runs in recent.values() for run in runs},
    )
    recent = {
        pid: [replace(run, active_seconds=active.get(run.pipeline_run_id)) for run in runs]
        for pid, runs in recent.items()
    }
    dependencies: dict[str, list[tuple[str, str]]] = {}
    for edge in fetch_pipeline_edges(conn):
        dependencies.setdefault(edge.pipeline_code, []).append(
            (edge.depends_on_pipeline_code, edge.kind)
        )
    ticks = _next_runs(
        conn, {v.pipeline_id for v in views if v.paused is None}, now, reparse_required
    )
    return tuple(
        replace(
            view,
            next_run=ticks.get(view.pipeline_id, (None, None))[0],
            schedule_problem=ticks.get(view.pipeline_id, (None, None))[1],
            recent_runs=tuple(recent.get(view.pipeline_id, ())),
            depends_on=tuple(dependencies.get(view.pipeline_code, ())),
        )
        for view in views
    )


def _recent_run(row: RowMapping) -> RecentRun:
    return RecentRun(
        row.pipeline_run_id,
        RunStatus(row.status),
        None if row.sla_status is None else SlaStatus(row.sla_status),
        None if row.start_date is None else as_utc(row.start_date),
        None if row.end_date is None else as_utc(row.end_date),
    )


def workspace_summary(conn: Connection, view: PipelineView) -> PipelineView:
    """Describe the latest whole run and available automatic admission paths."""
    row = conn.execute(
        statement(conn, "pipeline_workspace_summary"), {"pipeline_id": view.pipeline_id}
    ).one()
    latest = _recent_run(row._mapping) if row.pipeline_run_id is not None else None
    if latest is not None:
        active = active_seconds_by_run(conn, {latest.pipeline_run_id: latest.end_date})
        latest = replace(latest, active_seconds=active.get(latest.pipeline_run_id))
    return replace(
        view,
        latest_whole_run=latest,
        starts_on_upload=row.stewardable == YesNo.YES,
        waits_for_events=bool(row.waits_for_events),
    )


def _next_runs(
    conn: Connection, pipeline_ids: set[int], now: datetime, reparse_required: bool
) -> dict[int, tuple[datetime | None, str | None]]:
    """Find each scheduled pipeline's next running tick the way the controller does."""
    found: dict[int, tuple[datetime | None, str | None]] = {}
    rows = conn.execute(
        statement(conn, "controller_schedules"),
        {"pipeline_id": None, "reparse_required": reparse_required},
    )
    for row in rows:
        if row.run_schedule is None or row.pipeline_id not in pipeline_ids:
            continue
        try:
            zone, start = cursor(row._mapping, row.project_timezone, now)
            tick = schedule(conn, row._mapping, zone).first_run(max(start, now), HORIZON_DAYS)
        except EtlCraftError as error:
            found[row.pipeline_id] = (None, str(error))
            continue
        found[row.pipeline_id] = (
            (tick.instant, None)
            if tick is not None
            else (None, f"no run in the next {HORIZON_DAYS} days; check the schedule and calendar")
        )
    return found
