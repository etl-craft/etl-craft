"""The next occurrences of one pipeline's schedule, as the controller will see them.

Each occurrence is a tick of the same schedule, calendar and closed-day policy the controller
uses, from the controller's own cursor, so the preview and the scheduler agree. A tick the
calendar closes is listed with its reason; a pause and a start condition apply to all of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import ClassVar

from sqlalchemy.engine import Connection

from etl_craft.core.errors import EtlCraftError, UsageError
from etl_craft.engine.connection import read_snapshot
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.pauses import Pause, fetch_open_pause
from etl_craft.engine.repository.pipelines import fetch_pipeline_detail, resolve_pipeline_id
from etl_craft.engine.schedule_ticks import cursor, schedule
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.requests import PipelineInput

HORIZON_TICKS = 2_000


@dataclass(frozen=True, kw_only=True)
class SchedulePreviewInput(PipelineInput):
    """The next ``limit`` occurrences of a pipeline's schedule."""

    limit: int = 10

    def __post_init__(self) -> None:
        """Bound the preview before reading."""
        super().__post_init__()
        if not 1 <= self.limit <= 20:
            raise UsageError(f"`limit` is {self.limit}; expected 1 to 20 occurrences")


@dataclass(frozen=True)
class Occurrence:
    """One tick: its UTC and local due time, its run date, and why the calendar skips it."""

    at: datetime
    local: str
    run_date: date
    skipped: str | None = None


@dataclass(frozen=True)
class SchedulePreview:
    """A pipeline's next occurrences and everything that stops or delays them."""

    SCHEMA: ClassVar[str] = "etl-craft/schedule-preview/1"
    pipeline_code: str
    run_schedule: str | None
    timezone: str | None
    paused: Pause | None
    start_condition: str | None
    occurrences: tuple[Occurrence, ...]
    problem: str | None = None


def schedule_preview(ctx: OperationContext, request: SchedulePreviewInput) -> SchedulePreview:
    """Read one pipeline's next occurrences in a single snapshot."""
    with read_snapshot(ctx.engine) as conn:
        return preview(conn, ctx, request, datetime.now(UTC))


def preview(
    conn: Connection, ctx: OperationContext, request: SchedulePreviewInput, now: datetime
) -> SchedulePreview:
    """List the occurrences after ``now``, or say why there are none."""
    pipeline_id = resolve_pipeline_id(conn, request.pipeline_code)
    detail = fetch_pipeline_detail(conn, pipeline_id)
    paused = fetch_open_pause(conn, pipeline_id)
    reparse = bool(ctx.engine.get_execution_options().get("reparse_required"))
    row = conn.execute(
        statement(conn, "controller_schedules"),
        {"pipeline_id": pipeline_id, "reparse_required": reparse},
    ).one_or_none()
    base = SchedulePreview(
        request.pipeline_code, None, None, paused, detail.start_condition or None, ()
    )
    if row is None or row.run_schedule is None:
        return base
    found = row._mapping
    zone_name = found["schedule_timezone"] or found["project_timezone"]
    try:
        zone, start = cursor(found, found["project_timezone"], now)
        plan = schedule(conn, found, zone)
        tick = plan.next_tick(max(start, now))
        occurrences: list[Occurrence] = []
        for _ in range(HORIZON_TICKS):
            if len(occurrences) == request.limit:
                break
            local = tick.instant.astimezone(zone).isoformat()
            occurrences.append(Occurrence(tick.instant, local, tick.run_date, tick.skipped))
            tick = plan.next_tick(tick.instant)
    except EtlCraftError as error:
        return SchedulePreview(
            request.pipeline_code, found["run_schedule"], zone_name, paused,
            base.start_condition, (), str(error),
        )  # fmt: skip
    return SchedulePreview(
        request.pipeline_code,
        found["run_schedule"],
        zone_name,
        paused,
        base.start_condition,
        tuple(occurrences),
    )
