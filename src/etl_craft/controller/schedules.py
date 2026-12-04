"""Create durable schedule ticks, retaining only each definition's next deadline."""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy.engine import Engine, Row

from etl_craft.controller.catalog import CatalogSchedule
from etl_craft.core.actor import acting_as, current_actor
from etl_craft.core.calendars import Tick
from etl_craft.core.enums import InterventionAction, RunStatus, TriggerKind, YesNo
from etl_craft.core.errors import MetadataFileError, RunRefusedError
from etl_craft.core.restart import schedule_allowed
from etl_craft.engine import standing_pauses
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.intervention_rows import record_intervention
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.engine.run_creation import RunCreation, create
from etl_craft.engine.schedule_ticks import cursor as schedule_cursor
from etl_craft.engine.schedule_ticks import schedule as pipeline_schedule
from etl_craft.engine.schedule_ticks import schedule_key
from etl_craft.services.operations import OperationContext

logger = logging.getLogger("etl_craft.controller.schedules")


class Schedules:
    """Cache one future tick per active definition; history is the restart cursor."""

    def __init__(self) -> None:
        """Start with no deadlines until the Engine DB has been read."""
        self.catalog = CatalogSchedule()
        self.deadlines: dict[int, tuple[tuple[object, ...], datetime]] = {}
        self.reported: set[int] = set()

    def _project_allows(self, row: Row[tuple[object, ...]]) -> bool:
        """Whether the project's setting lets ticks start runs; a value that is not one stops it."""
        try:
            return schedule_allowed(str(row.project_allowed))
        except MetadataFileError as error:
            if row.pipeline_id not in self.reported:
                self.reported.add(row.pipeline_id)
                logger.error(
                    "pipeline %s: no scheduled runs; project setting: %s", row.pipeline_code, error
                )
            return False

    def refresh(
        self, ctx: OperationContext, now: datetime, stop: threading.Event | None = None
    ) -> None:
        """Record missed ticks and enqueue due work in short transactions."""
        self.catalog.refresh(ctx, now, stop)
        if not schedule_allowed(ctx.config.allowed_auto_restarts):
            return
        with ctx.engine.connect() as conn:
            rows = conn.execute(
                statement(conn, "controller_schedules"),
                {
                    "pipeline_id": None,
                    "reparse_required": bool(
                        ctx.engine.get_execution_options().get("reparse_required")
                    ),
                },
            ).all()
        active = {r.pipeline_id for r in rows if r.run_schedule is not None}
        self.deadlines = {p: v for p, v in self.deadlines.items() if p in active}
        with ctx.engine.connect() as conn:
            paused = set(conn.execute(statement(conn, "schedule_paused_ids")).scalars())
        for row in rows:
            if stop is not None and stop.is_set():
                return
            if (
                row.run_schedule is None
                or row.pipeline_id in paused
                or not self._project_allows(row)
            ):
                continue
            zone, cursor = schedule_cursor(row._mapping, row.project_timezone, now)
            with ctx.engine.connect() as conn:
                plan = pipeline_schedule(conn, row._mapping, zone)
            signature = (plan, row.schedule_start_date, row.last_run_key, row.resumed_at)
            cached = self.deadlines.get(row.pipeline_id)
            if cached is not None and cached[0] == signature and cached[1] > now:
                continue
            tick = plan.next_tick(cursor)
            retained: deque[Tick] = deque()
            count = row.max_catchup_runs if row.catchup == YesNo.YES else 1
            with acting_as(ctx.actor), selected_project(int(row.project_id)):
                while tick.instant <= now:
                    if stop is not None and stop.is_set():
                        return
                    if tick.skipped is not None:
                        _create_tick(ctx.engine, row.pipeline_id, tick, tick.skipped)
                    else:
                        if len(retained) == count:
                            # Beyond the catch-up count: no run row; Monitor shows it missed.
                            _skip_tick(
                                ctx.engine,
                                row.pipeline_id,
                                retained.popleft(),
                                "missed while no controller was running",
                            )
                        retained.append(tick)
                    tick = plan.next_tick(tick.instant)
                if not _admit_retained(ctx.engine, row, retained, stop):
                    return
            self.deadlines[row.pipeline_id] = (signature, tick.instant)


def _admit_retained(
    engine: Engine,
    row: Row[tuple[object, ...]],
    retained: Iterable[Tick],
    stop: threading.Event | None,
) -> bool:
    """Queue each due tick, or only remember it while the pipeline's run is still active.

    Return False when told to stop.
    """
    for kept in retained:
        if stop is not None and stop.is_set():
            return False
        if row.pending and row.overlap_policy == "SKIP":
            # Its run is still active: the tick starts nothing and leaves no run row.
            _skip_tick(engine, row.pipeline_id, kept, "the previous run is still active")
        else:
            _create_tick(engine, row.pipeline_id, kept, None)
    return True


def _skip_tick(engine: Engine, pipeline_id: int, tick: Tick, why: str) -> None:
    """Remember a tick that starts nothing and leaves no run row, so the schedule moves past it."""
    key = schedule_key(tick.instant)
    with engine.begin() as conn:
        conn.execute(
            statement(conn, "schedule_cursor_advance"),
            {"pipeline_id": pipeline_id, "tick_key": key, "now": datetime.now(UTC)},
        )
    logger.info("pipeline_id=%d: tick %s skipped: %s", pipeline_id, key, why)


def _create_tick(engine: Engine, pipeline_id: int, tick: Tick, reason: str | None) -> None:
    """Commit one tick and its reason without holding the writer lock across catch-up."""
    with engine.begin() as conn:
        try:
            standing_pauses.assert_admission(conn, pipeline_id)
        except RunRefusedError as error:
            logger.info("%s", error)
            return
        key = schedule_key(tick.instant)
        existing = conn.execute(
            statement(conn, "scheduled_tick_exists"),
            {"pipeline_id": pipeline_id, "run_key": key},
        ).scalar_one_or_none()
        if existing is not None:
            return
        status = RunStatus.SKIPPED if reason else RunStatus.QUEUED
        run_id = create(
            conn,
            pipeline_id,
            current_actor(),
            RunCreation(
                run_date=tick.run_date,
                trigger_kind=TriggerKind.SCHEDULE,
                run_key=key,
                status=status,
            ),
        )
        record_intervention(
            conn,
            pipeline_id=pipeline_id,
            pipeline_run_id=run_id,
            action=InterventionAction.NEW_RUN,
            reason=reason or "scheduled tick",
            requested_by=current_actor().name,
            to_status=status,
        )
