"""The Operations Monitor: failing, late, waiting and running work across visible projects.

One read classifies every row once, in the first bucket that applies: a pipeline whose latest
whole run failed in the window, late work (scheduled starts that never happened, scheduled runs
still queued after their grace, runs past their SLA), runs waiting for capacity or a gate, and
running runs. Missed starts are derived from the schedule, its calendar and the recorded
scheduled run keys, never from the scheduler's cursor. Counts cover every visible row; pages
hold 50 rows.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import ClassVar

from sqlalchemy.engine import Connection, RowMapping

from etl_craft.core.calendars import BusinessCalendar, Schedule, Tick, parse_weekend
from etl_craft.core.enums import ApiRole, NonBusinessDay, RunStatus, TriggerKind, YesNo
from etl_craft.core.enums_monitor import MonitorBucket, MonitorFacet
from etl_craft.core.errors import EtlCraftError, UsageError
from etl_craft.core.restart import schedule_allowed
from etl_craft.core.time import as_utc
from etl_craft.engine.connection import read_snapshot
from etl_craft.engine.queries import statement
from etl_craft.engine.runlog import as_date
from etl_craft.engine.schedule_ticks import schedule_key, start_boundary
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.permissions import condition_visibility
from etl_craft.services.operations.requests import MonitorInput

PAGE_ROWS = 50
GRACE = timedelta(minutes=5)
TICK_BUDGET = 20_000
RANK = {bucket: index for index, bucket in enumerate(MonitorBucket)}


@dataclass(frozen=True)
class MonitorRow:
    """One pipeline or run that needs attention, or is running."""

    bucket: MonitorBucket
    facet: MonitorFacet
    project_code: str
    environment_type: str
    pipeline_code: str
    since: datetime
    pipeline_run_id: int | None = None
    run_status: RunStatus | None = None
    due_at: datetime | None = None
    occurrences: int | None = None
    detail: str | None = None


@dataclass(frozen=True)
class MonitorCoverage:
    """The window read, and from when scheduled starts were checked."""

    window_start: datetime
    missed_starts_from: datetime
    complete: bool


@dataclass(frozen=True)
class MonitorView:
    """A page of Monitor rows with exact counts for every visible row."""

    SCHEMA: ClassVar[str] = "etl-craft/monitor/1"
    as_of: datetime
    counts: dict[str, int]
    rows: tuple[MonitorRow, ...]
    coverage: MonitorCoverage
    cursor: str | None = None


def monitor(ctx: OperationContext, request: MonitorInput) -> MonitorView:
    """Read one Monitor page in a single snapshot."""
    with read_snapshot(ctx.engine) as conn:
        return build(conn, ctx, request, datetime.now(UTC))


def build(
    conn: Connection, ctx: OperationContext, request: MonitorInput, now: datetime
) -> MonitorView:
    """Classify, count and page every visible row as of ``now``."""
    visible = None if ctx.role == ApiRole.ADMIN else frozenset(condition_visibility(conn, ctx))

    def shown(pipeline_id: int, project_code: str) -> bool:
        in_project = request.project_code is None or project_code == request.project_code
        return in_project and (visible is None or pipeline_id in visible)

    window_start = now - timedelta(hours=request.window_hours)
    reparse = bool(ctx.engine.get_execution_options().get("reparse_required"))
    plans = _plans(conn, ctx, reparse, shown, now)
    missed, coverage = _missed_starts(conn, plans, window_start, now)
    graces = {plan.pipeline_id: plan.grace for plan in plans}
    rows = [*_run_rows(conn, window_start, now, shown, graces), *missed]
    counts = {str(bucket): sum(row.bucket == bucket for row in rows) for bucket in MonitorBucket}
    chosen = sorted(
        (row for row in rows if request.bucket is None or row.bucket == request.bucket), key=_order
    )
    page, after = _page(chosen, request)
    return MonitorView(now, counts, tuple(page), coverage, after)


def _order(row: MonitorRow) -> tuple[int, float, str]:
    identity = f"{row.project_code}.{row.pipeline_code}.{row.pipeline_run_id or ''}"
    return RANK[row.bucket], -row.since.timestamp(), identity


def _scope(request: MonitorInput) -> str:
    text = f"{request.bucket}|{request.project_code}|{request.window_hours}"
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _page(rows: list[MonitorRow], request: MonitorInput) -> tuple[list[MonitorRow], str | None]:
    """Return the rows after the cursor, and the cursor after them."""
    start = 0
    if request.cursor is not None:
        try:
            decoded = json.loads(base64.urlsafe_b64decode(request.cursor.encode()))
            scope, rank, since, identity = decoded
            key = (int(rank), float(since), str(identity))
        except (ValueError, TypeError) as error:
            raise UsageError("Filters changed. Start again from the first page.") from error
        if scope != _scope(request):
            raise UsageError("Filters changed. Start again from the first page.")
        start = next((i for i, row in enumerate(rows) if _order(row) > key), len(rows))
    page = rows[start : start + PAGE_ROWS]
    if start + PAGE_ROWS >= len(rows):
        return page, None
    last = _order(page[-1])
    token = json.dumps([_scope(request), *last])
    return page, base64.urlsafe_b64encode(token.encode()).decode()


def _run_rows(
    conn: Connection,
    window_start: datetime,
    now: datetime,
    shown: Callable[[int, str], bool],
    graces: dict[int, timedelta],
) -> Iterable[MonitorRow]:
    for row in conn.execute(statement(conn, "monitor_runs"), {"window_start": window_start}):
        found = row._mapping
        if shown(int(found["pipeline_id"]), str(found["project_code"])):
            classified = _classify(found, now, graces.get(int(found["pipeline_id"]), GRACE))
            if classified is not None:
                yield classified


def _classify(row: RowMapping, now: datetime, grace: timedelta) -> MonitorRow | None:
    status = RunStatus(row["status"])
    start = as_utc(row["start_date"])
    base = MonitorRow(
        MonitorBucket.RUNNING,
        MonitorFacet.RUNNING,
        str(row["project_code"]),
        str(row["environment_type"]),
        str(row["pipeline_code"]),
        start,
        int(row["pipeline_run_id"]),
        status,
    )
    if row["end_date"] is not None:
        return _ended(row, base, status)
    if status == RunStatus.QUEUED:
        due = _tick_instant(row)
        if due is not None and due + grace <= now:
            return replace(base, bucket=MonitorBucket.LATE, facet=MonitorFacet.QUEUED_LATE,
                           since=due, due_at=due)  # fmt: skip
        return replace(base, bucket=MonitorBucket.WAITING, facet=MonitorFacet.QUEUED)
    late = _sla(row, base, start, now)
    if late is not None:
        return late
    waiting = [as_utc(v) for v in (row["queued_since"], row["gate_since"]) if v is not None]
    if not row["running_attempts"] and waiting:
        detail = "Waiting at a gate" if row["gate_since"] is not None else "Tasks queued"
        return replace(base, bucket=MonitorBucket.WAITING, facet=MonitorFacet.WAITING,
                       since=min(waiting), detail=detail)  # fmt: skip
    return base


def _ended(row: RowMapping, base: MonitorRow, status: RunStatus) -> MonitorRow | None:
    end = as_utc(row["end_date"])
    if status == RunStatus.FAILED:
        if row["pipeline_run_id"] != row["latest_whole_run_id"]:
            return None
        return replace(base, bucket=MonitorBucket.FAILING, facet=MonitorFacet.FAILED, since=end)
    breached = row["sla_breached_at"]
    return replace(
        base,
        bucket=MonitorBucket.LATE,
        facet=MonitorFacet.SLA_BREACHED,
        since=as_utc(breached) if breached is not None else end,
    )


def _sla(row: RowMapping, base: MonitorRow, start: datetime, now: datetime) -> MonitorRow | None:
    hours = row["sla_in_hours"]
    deadline = None if hours is None else start + timedelta(hours=float(hours))
    if row["sla_breached_at"] is not None:
        breached = as_utc(row["sla_breached_at"])
        return replace(base, bucket=MonitorBucket.LATE, facet=MonitorFacet.SLA_BREACHED,
                       since=breached, due_at=deadline)  # fmt: skip
    if deadline is not None and now > deadline:
        return replace(base, bucket=MonitorBucket.LATE, facet=MonitorFacet.SLA_OVERDUE,
                       since=deadline, due_at=deadline)  # fmt: skip
    return None


def _tick_instant(row: RowMapping) -> datetime | None:
    key = str(row["run_key"])
    if row["trigger_kind"] != TriggerKind.SCHEDULE or not key.startswith("schedule:"):
        return None
    try:
        return as_utc(datetime.fromisoformat(key.removeprefix("schedule:")))
    except ValueError:
        return None


@dataclass
class _Plan:
    """A visible schedule that should be starting runs, or why its coverage is unavailable."""

    pipeline_id: int
    project_code: str
    environment_type: str
    pipeline_code: str
    boundary: datetime
    schedule: Schedule | None = None
    problem: str | None = None
    ticks: list[Tick] = field(default_factory=list)
    grace: timedelta = GRACE


def _plans(
    conn: Connection,
    ctx: OperationContext,
    reparse: bool,
    shown: Callable[[int, str], bool],
    now: datetime,
) -> list[_Plan]:
    """Read every schedule that runs on its own, with its calendar, in two statements."""
    if not schedule_allowed(ctx.config.allowed_auto_restarts):
        return []
    rows = [
        r._mapping
        for r in conn.execute(
            statement(conn, "controller_schedules"),
            {"pipeline_id": None, "reparse_required": reparse},
        )
        if r.run_schedule is not None and not r.paused and shown(r.pipeline_id, r.project_code)
    ]
    calendars = _calendars(conn) if any(r["calendar_id"] is not None for r in rows) else {}
    return [plan for plan in (_plan(row, calendars, now) for row in rows) if plan is not None]


def _plan(
    row: RowMapping, calendars: dict[int, BusinessCalendar | None], now: datetime
) -> _Plan | None:
    try:
        if not schedule_allowed(str(row["project_allowed"])):
            return None
        boundary = row["updated_date"]
        # Never the latest scheduled run: an earlier tick may still have no run.
        zone, start = start_boundary(row, row["project_timezone"], now)
    except EtlCraftError as error:
        return _unavailable(row, str(error))
    plan = _Plan(
        int(row["pipeline_id"]),
        str(row["project_code"]),
        str(row["environment_type"]),
        str(row["pipeline_code"]),
        max(start, as_utc(boundary)) if boundary is not None else start,
    )
    calendar = None
    if row["calendar_id"] is not None:
        calendar = calendars.get(int(row["calendar_id"]))
        if calendar is None:
            plan.problem = "its calendar is missing or inactive"
            return plan
    policy = NonBusinessDay(row["non_business_day"] or NonBusinessDay.SKIP)
    plan.schedule = Schedule(str(row["run_schedule"]), zone, calendar, policy)
    return plan


def _unavailable(row: RowMapping, problem: str) -> _Plan:
    return _Plan(
        int(row["pipeline_id"]),
        str(row["project_code"]),
        str(row["environment_type"]),
        str(row["pipeline_code"]),
        datetime.min.replace(tzinfo=UTC),
        problem=problem,
    )


def _calendars(conn: Connection) -> dict[int, BusinessCalendar | None]:
    """Read every calendar with its holidays; an inactive calendar maps to ``None``."""
    found: dict[int, tuple[str, str, bool, dict[date, str | None]]] = {}
    for row in conn.execute(statement(conn, "monitor_calendars")):
        entry = found.setdefault(
            int(row.calendar_id),
            (row.calendar_code, row.weekend_days, row.active_flag == YesNo.YES, {}),
        )
        if row.holiday_date is not None:
            entry[3][as_date(row.holiday_date)] = row.holiday_name
    calendars: dict[int, BusinessCalendar | None] = {}
    for calendar_id, (code, weekend, active, holidays) in found.items():
        try:
            calendars[calendar_id] = (
                BusinessCalendar(code, parse_weekend(code, weekend), holidays) if active else None
            )
        except EtlCraftError:
            calendars[calendar_id] = None
    return calendars


def _missed_starts(
    conn: Connection, plans: list[_Plan], window_start: datetime, now: datetime
) -> tuple[list[MonitorRow], MonitorCoverage]:
    """Find due ticks without a run, shortening the window if the tick budget is exceeded."""
    rows = [_coverage_row(plan, now) for plan in plans if plan.problem is not None]
    scheduled = [plan for plan in plans if plan.schedule is not None]
    start = window_start
    while not _enumerate(scheduled, start, now):
        start = now - (now - start) / 2
    complete = start == window_start
    coverage = MonitorCoverage(window_start, start, complete)
    candidates = [plan for plan in scheduled if plan.ticks]
    if not candidates:
        return rows, coverage
    first = min(plan.ticks[0].instant for plan in candidates)
    keys = conn.execute(
        statement(conn, "monitor_schedule_keys"), {"first_key": schedule_key(first)}
    ).all()
    recorded = {(int(r.pipeline_id), str(r.run_key)) for r in keys if r.handled == "N"}
    handled = {int(r.pipeline_id): str(r.run_key) for r in keys if r.handled == "Y"}
    for plan in candidates:
        decided = handled.get(plan.pipeline_id, "")
        missing = [
            tick.instant
            for tick in plan.ticks
            if tick.instant + plan.grace <= now
            and (plan.pipeline_id, schedule_key(tick.instant)) not in recorded
            and schedule_key(tick.instant) > decided
        ]
        if missing:
            rows.append(_missed_row(plan, missing))
    return rows, coverage


def _enumerate(plans: list[_Plan], start: datetime, now: datetime) -> bool:
    """List each plan's running ticks after ``start``; False when the budget runs out.

    Plans that share a schedule (expression, zone, calendar and policy) are enumerated once
    and cut at each plan's own boundary.
    """
    budget = TICK_BUDGET
    groups: dict[tuple[object, ...], list[_Plan]] = {}
    for plan in plans:
        assert plan.schedule is not None
        shared = plan.schedule
        groups.setdefault(
            (shared.expr, shared.zone, id(shared.calendar), shared.policy), []
        ).append(plan)
    for members in groups.values():
        schedule = members[0].schedule
        assert schedule is not None
        first = max(start, min(plan.boundary for plan in members))
        try:
            ticks, budget = _ticks(schedule, first, now, budget)
            grace = _grace(schedule, ticks)
        except EtlCraftError as error:
            for plan in members:
                plan.problem, plan.schedule, plan.ticks = str(error), None, []
            continue
        if budget < 0:
            return False
        for plan in members:
            after = max(start, plan.boundary)
            plan.ticks = [tick for tick in ticks if tick.instant > after and tick.skipped is None]
            plan.grace = grace
    return True


def _ticks(
    schedule: Schedule, first: datetime, now: datetime, budget: int
) -> tuple[list[Tick], int]:
    ticks = []
    tick = schedule.next_tick(first)
    while tick.instant <= now and budget >= 0:
        budget -= 1
        ticks.append(tick)
        tick = schedule.next_tick(tick.instant)
    return ticks, budget


def _grace(schedule: Schedule, ticks: list[Tick]) -> timedelta:
    """Return the lesser of five minutes and the schedule's interval at its latest tick."""
    if not ticks:
        return GRACE
    latest = ticks[-1].instant
    return min(GRACE, schedule.next_tick(latest).instant - latest)


def _missed_row(plan: _Plan, missing: list[datetime]) -> MonitorRow:
    count = len(missing)
    return MonitorRow(
        MonitorBucket.LATE,
        MonitorFacet.MISSED_START,
        plan.project_code,
        plan.environment_type,
        plan.pipeline_code,
        missing[0],
        due_at=missing[-1],
        occurrences=count,
        detail=f"{count} scheduled {'start' if count == 1 else 'starts'} with no run",
    )


def _coverage_row(plan: _Plan, now: datetime) -> MonitorRow:
    return MonitorRow(
        MonitorBucket.LATE,
        MonitorFacet.COVERAGE_UNAVAILABLE,
        plan.project_code,
        plan.environment_type,
        plan.pipeline_code,
        now,
        detail=f"Schedule coverage unavailable: {plan.problem}",
    )
