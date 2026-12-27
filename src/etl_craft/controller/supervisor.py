"""Supervise active local runs while holding deployment leadership."""

from __future__ import annotations

import contextvars
import logging
import threading
import time
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from sqlalchemy.exc import SQLAlchemyError

from etl_craft.controller.alerts import AlertTasks
from etl_craft.controller.leadership import leadership
from etl_craft.controller.restarts import Restarts
from etl_craft.controller.retention import RetentionSchedule
from etl_craft.controller.schedules import Schedules
from etl_craft.core.actor import ActorKind, acting_as
from etl_craft.core.definitions import Definition, using
from etl_craft.core.enums import DeploymentTopology, YesNo
from etl_craft.core.errors import (
    ConfigurationError,
    ConnectionTestError,
    EngineDbError,
    EtlCraftError,
)
from etl_craft.core.metrics import Metrics
from etl_craft.core.outage import OutageBudget
from etl_craft.core.restart import schedule_allowed
from etl_craft.engine.metrics import install
from etl_craft.engine.queries import statement
from etl_craft.engine.repository import controllers
from etl_craft.engine.repository.dependencies import PipelineGraphData, fetch_pipeline_graph
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.engine.retry import TRANSIENT_ERRORS
from etl_craft.engine.runlog import RunSelector
from etl_craft.execution import pipeline, run_types
from etl_craft.execution.pools.local import LocalPool
from etl_craft.execution.pools.provider import create_pool
from etl_craft.execution.pools.queue import QueuePool
from etl_craft.execution.reconcile import reconcile
from etl_craft.execution.trigger_waits import settle_ended_parent_waits
from etl_craft.services.cloning import run_hooks
from etl_craft.services.operations import OperationContext
from etl_craft.services.operations.child_admission import guarded_children
from etl_craft.services.operations.trigger_controls import cascade_children

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ActiveRun:
    """One exact run and the cached graph used for its execution."""

    project_id: int
    pipeline_id: int
    pipeline_run_id: int
    pipeline_code: str
    backfill: bool
    graph_data: PipelineGraphData


class WorkingSet:
    """Retain each active run's admitted graph until that run ends."""

    def __init__(self) -> None:
        """Start with no cached history or graphs."""
        self.graphs: dict[int, PipelineGraphData] = {}

    def refresh(self, ctx: OperationContext) -> list[ActiveRun]:
        """Read admitted runs and eligible queued runs without retaining terminal history."""
        with ctx.engine.connect() as conn:
            rows = conn.execute(statement(conn, "controller_active_runs")).all()
            active = {row.pipeline_run_id for row in rows}
            self.graphs = {key: value for key, value in self.graphs.items() if key in active}
            result = []
            for row in rows:
                if row.pipeline_run_id not in self.graphs:
                    with using(Definition.read(row.metadata_snapshot, row.pipeline_run_id)):
                        self.graphs[row.pipeline_run_id] = fetch_pipeline_graph(
                            conn, row.pipeline_id
                        )
                result.append(
                    ActiveRun(
                        row.project_id,
                        row.pipeline_id,
                        row.pipeline_run_id,
                        row.pipeline_code,
                        row.backfill == YesNo.YES,
                        self.graphs[row.pipeline_run_id],
                    )
                )
            return result


RunJob = tuple[Generator[float, None, run_types.PipelineOutcome], contextvars.Context]


def _close(job: RunJob | None) -> None:
    assert job is not None
    steps, context = job
    context.run(steps.close)


@dataclass
class _Supervisor:
    """The controller's working state: cached graphs, schedules and the runs it advances."""

    ctx: OperationContext
    stop: threading.Event
    pool: LocalPool | QueuePool
    working: WorkingSet = field(default_factory=WorkingSet)
    schedules: Schedules = field(default_factory=Schedules)
    alerts: AlertTasks = field(default_factory=AlertTasks)
    restarts: Restarts = field(default_factory=Restarts)
    retention: RetentionSchedule = field(default_factory=RetentionSchedule)
    jobs: dict[int, RunJob | None] = field(default_factory=dict)
    next_heartbeat: float = 0.0
    retry_after: dict[int, tuple[float, float]] = field(default_factory=dict)
    metrics: Metrics = field(default_factory=Metrics)

    def advance(self, run_id: int) -> None:
        """Advance a run, or keep its ID pending after an outage closes its generator."""
        job = self.jobs[run_id]
        assert job is not None
        steps, context = job
        self.metrics.progress = time.monotonic()
        try:
            context.run(next, steps)
        except StopIteration as done:
            del self.jobs[run_id]
            self.retry_after.pop(run_id, None)
            logger.info("%s", done.value.message)
        except (
            ConnectionTestError,
            EngineDbError,
            SQLAlchemyError,
            ConnectionError,
            TimeoutError,
        ) as error:
            self._defer(run_id, error)
        except (EtlCraftError, InterruptedError, OSError):
            del self.jobs[run_id]
            self.retry_after.pop(run_id, None)
            logger.exception("pipeline_run_id=%s: controller could not finish run", run_id)
            context.run(steps.close)

    def _defer(self, run_id: int, error: BaseException) -> None:
        """Release the closed generator and throttle attempts to adopt its run again."""
        if self.stop.is_set():
            del self.jobs[run_id]
            self.retry_after.pop(run_id, None)
            return
        self.jobs[run_id] = None
        previous = self.retry_after.get(run_id)
        delay = 2.0 if previous is None else min(60.0, previous[1] * 2)
        self.retry_after[run_id] = (time.monotonic() + delay, delay)
        if previous is None:
            logger.warning(
                "pipeline_run_id=%s: controller advance interrupted: %s; retrying with backoff",
                run_id,
                error,
            )

    def supervise_once(self, controller_id: int) -> None:
        """Heartbeat, reconcile, admit due schedules and restarts, advance and adopt runs."""
        self.metrics.progress = time.monotonic()
        if time.monotonic() >= self.next_heartbeat:
            controllers.heartbeat(self.ctx.engine, controller_id)
            self.next_heartbeat = time.monotonic() + 15
        reconcile(self.ctx.engine)
        from etl_craft.services.operations.alert_admission import admit_pending

        admit_pending(self.ctx, reported=self.alerts.reported)
        cascade_children(self.ctx)
        settle_ended_parent_waits(self.ctx.engine, datetime.now(UTC))
        self.schedules.refresh(self.ctx, datetime.now(UTC), self.stop)
        self.restarts.refresh(self.ctx, datetime.now(UTC), self.stop)
        self.retention.refresh(self.ctx, datetime.now(UTC), self.stop)
        self._advance_runs()
        if not self.stop.is_set():
            self.alerts.advance(self.ctx, self.pool)

    def _advance_runs(self) -> None:
        """Retry deferred runs after refreshing their eligibility and ownership."""
        deferred = {run_id for run_id, job in self.jobs.items() if job is None}
        for run_id in list(self.jobs):
            if run_id not in deferred:
                self.advance(run_id)
        active = self.working.refresh(self.ctx)
        for run_id in deferred - {run.pipeline_run_id for run in active}:
            del self.jobs[run_id]
            self.retry_after.pop(run_id, None)
        for run in active:
            if self.stop.is_set():
                break
            run_id = run.pipeline_run_id
            due, _ = self.retry_after.get(run_id, (0.0, 0.0))
            if (
                (run_id not in self.jobs or run_id in deferred)
                and due <= time.monotonic()
                and self._unowned(run_id)
            ):
                self._adopt(run)

    def _unowned(self, run_id: int) -> bool:
        with self.ctx.engine.connect() as conn:
            row = conn.execute(statement(conn, "run_lease"), {"row_id": run_id}).one()
        return row.owner_id is None

    def _adopt(self, run: ActiveRun) -> None:
        steps = pipeline.pipeline_steps(
            self.ctx.engine,
            self.ctx.config,
            run.pipeline_code,
            selector=RunSelector(run_id=run.pipeline_run_id),
            backfill="controller resumes backfill" if run.backfill else None,
            # A run that loses its lease stops its own tasks, never this process.
            child=replace(self.ctx.child, cancel=None),
            hooks=run_hooks(self.ctx.config, self.ctx.engine),
            stop_dispatch=self.stop,
            graph_data=run.graph_data,
            pool=self.pool,
        )
        with selected_project(run.project_id):
            self.jobs[run.pipeline_run_id] = (steps, contextvars.copy_context())
        self.advance(run.pipeline_run_id)

    def drain(self, controller_id: int) -> None:
        """Stop admitting, let running work end within the grace period, then record the stop."""
        self.stop.set()
        grace = self.ctx.config.limits.shutdown_grace_seconds
        if self.ctx.config.deployment == DeploymentTopology.CONTROLLER_AGENTS:
            grace = 0  # Agents own the running tasks; the next controller observes them.
        deadline = time.monotonic() + grace
        # A run that waits for its admission or its warehouse has no lease and no task to drain.
        for run_id, job in list(self.jobs.items()):
            if job is None or self._unowned(run_id):
                if job is not None:
                    _close(job)
                del self.jobs[run_id]
        if self.jobs and grace:
            logger.info(
                "controller_id=%s: stopping; running tasks may finish within %d s "
                "(Orchestration.Shutdown_grace_seconds)",
                controller_id,
                grace,
            )
        while self.jobs and time.monotonic() < deadline:
            for run_id in list(self.jobs):
                self.advance(run_id)
            if self.jobs:
                time.sleep(0.1)
        # Together, because each waits for its own tasks to stop.
        with ThreadPoolExecutor(max(1, len(self.jobs))) as closing:
            list(closing.map(_close, self.jobs.values()))
        self.pool.close()
        controllers.heartbeat(self.ctx.engine, controller_id, stopped=True)
        logger.info("controller_id=%s: controller stopped", controller_id)


def serve(ctx: OperationContext, stop: threading.Event) -> None:
    """Run until shutdown; ride out Engine DB outages within their budget."""
    if ctx.actor.kind != ActorKind.SERVICE:
        raise ConfigurationError(
            f"controller account={ctx.actor.name!r}, kind={ctx.actor.kind}; expected SERVICE; "
            "set ETL_CRAFT_TOKEN to an administrator service account token"
        )
    metrics = install(ctx.engine)
    supervisor = _Supervisor(
        ctx, stop, create_pool(ctx.engine, ctx.config, guarded_children(ctx)), metrics=metrics
    )
    outage = OutageBudget(ctx.config.limits.engine_db_outage_seconds)
    try:
        with acting_as(ctx.actor), leadership(ctx.engine, ctx.config) as leader:
            from etl_craft.controller.reparse import initialize

            reconcile(ctx.engine)
            supervisor.schedules.catalog.startup(initialize(ctx))
            from etl_craft.engine.upload_recovery import recover_uploads

            recover_uploads(ctx.engine, ctx.config)
            controller_id = controllers.start(ctx.engine, ctx.config.allowed_auto_restarts)
            metrics.leader = True
            logger.info("controller_id=%s: controller active", controller_id)
            if not schedule_allowed(ctx.config.allowed_auto_restarts):
                logger.info(
                    "Orchestration.Allowed_auto_restarts=%s: no scheduled pipeline runs",
                    ctx.config.allowed_auto_restarts,
                )
            try:
                while not stop.is_set():
                    try:
                        leader.hold()
                        started = time.perf_counter()
                        try:
                            supervisor.supervise_once(controller_id)
                        finally:
                            metrics.add(
                                "controller_tick_duration_seconds",
                                (),
                                time.perf_counter() - started,
                            )
                        leader.wait(stop)
                    except TRANSIENT_ERRORS as error:
                        stop.wait(outage.failed("supervising runs", error))
                        continue
                    outage.recovered("supervising runs")
            finally:
                try:
                    supervisor.drain(controller_id)
                finally:
                    supervisor.schedules.catalog.close()
                    supervisor.retention.close()
    except SQLAlchemyError as error:
        raise EngineDbError(
            f"controller lost its Engine DB connection: {error}; restore it and restart controller"
        ) from error
    finally:
        metrics.leader = False
        metrics.progress = None
        supervisor.schedules.catalog.close()
        supervisor.retention.close()
        supervisor.pool.close()
