"""Cooperative ready-task dispatch; gate waits never enter the pool."""

from __future__ import annotations

import contextvars
import logging
import threading
import time
from collections.abc import Callable, Collection
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta

from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.config import ConnectorConfig
from etl_craft.core.enums import (
    SETTLED_STATUSES,
    AttemptStatus,
    ControlAction,
    DeploymentTopology,
    Handler,
    RunStatus,
)
from etl_craft.core.errors import DrainRefusedError, EtlCraftError, StaleTransitionError
from etl_craft.core.graph import DependencyGraph, TaskRunState
from etl_craft.core.outage import OutageBudget
from etl_craft.dialects.engine import for_engine
from etl_craft.engine import controls, runlog, standing_pauses
from etl_craft.engine.queries import statement
from etl_craft.engine.repository import trackers
from etl_craft.engine.repository.intervention_rows import resolve_rerun
from etl_craft.engine.repository.tasks import fetch_task_execution_detail, fetch_task_parameters
from etl_craft.engine.retry import TRANSIENT_ERRORS
from etl_craft.execution import control_flow, leases
from etl_craft.execution.attempt_records import refuse_attempt, run_cancelled
from etl_craft.execution.attempt_types import ChildOptions, TaskRun
from etl_craft.execution.events import EventCheck, check_event
from etl_craft.execution.file_events import FileEvents
from etl_craft.execution.gates import Clock, CrossPipelineCheck, TrackedGate, check_gate
from etl_craft.execution.interventions import record_gate_bypass
from etl_craft.execution.pools import ExecutionHandle, HandleState, Pool, slot_kind
from etl_craft.execution.pools.local import LocalPool
from etl_craft.execution.pools.provider import create_pool
from etl_craft.execution.pools.queue import QueuePool, restore
from etl_craft.execution.reconcile import reconcile
from etl_craft.execution.retries import refresh_retries
from etl_craft.execution.runner import admit_attempt, preflight
from etl_craft.execution.trigger_waits import check_trigger_waits

logger = logging.getLogger(__name__)

# While attempts run and nothing this process can see has changed, the run is re-read from the
# Engine DB at most this often; an ended local attempt or a cancel is acted on at once.
ENGINE_POLL_SECONDS = 1.0


class Scheduler:
    """Advance one run without sleeping; submit attempts to the pool only after admission."""

    def __init__(
        self,
        engine: Engine,
        config: ConnectorConfig,
        pipeline_code: str,
        pipeline_id: int,
        pipeline_run_id: int,
        task_codes: dict[int, str],
        graph: DependencyGraph,
        *,
        force: bool,
        clock: Clock,
        child: ChildOptions,
        pool: Pool | None,
        paused: Callable[[], bool],
        settle: Callable[[bool, Collection[int]], list[int]],
    ) -> None:
        """Keep run state; a pool of its own is made when none is given."""
        self.engine, self.config = engine, config
        self.pipeline_code, self.pipeline_id = pipeline_code, pipeline_id
        self.pipeline_run_id, self.task_codes, self.graph = pipeline_run_id, task_codes, graph
        self.force, self.clock, self.paused, self.settle = force, clock, paused, settle
        self.cancel = leases.run_cancel()
        self.grace_seconds = child.kill_grace_seconds
        self.gate = TrackedGate(
            clock, config.dependency_gates, config.limits.gate_wait_minutes * 60
        )
        self.own_pool: LocalPool | QueuePool | None = None
        if pool is None:
            self.own_pool = create_pool(engine, config, child)
            pool = self.own_pool
        self.pool: Pool = pool
        self.handlers: dict[int, str] = {}
        self.jobs: dict[int, ExecutionHandle] = (
            {t: h for t, h in restore(engine, pipeline_run_id).items() if t in task_codes}
            if config.deployment == DeploymentTopology.CONTROLLER_AGENTS
            else {}
        )
        self.unclaimed: set[int] = set()
        self.event_stops: dict[int, threading.Event] = {}
        self.sql_events: dict[int, bool] = {}
        self.event_due: dict[int, EventCheck] = {}
        self.file_events = FileEvents()
        self.event_checks: dict[int, Future[EventCheck]] = {}
        self.event_executor: ThreadPoolExecutor | None = None
        self.attempted: set[int] = set(self.jobs)
        self.reruns: set[int] = set()
        self.completed: set[int] = set()
        self.failures_final = False
        self.after_failure: list[int] = []
        self.never_ready: list[int] = []
        self.next_check_at: datetime | None = None
        self.outage = OutageBudget(config.limits.engine_db_outage_seconds)
        self.engine_due: datetime | None = None
        self.failed_event_task: int | None = None

    def step_riding_outages(self) -> bool:
        """Step, treating a dropped Engine DB connection as not settled until it answers.

        Each step recomputes the run from the Engine DB and commits its writes one by one, so
        repeating it after a dropped connection is safe. A longer outage raises
        ``EngineDbError``.
        """
        self.failed_event_task = None
        what = f"{self.pipeline_code}: pipeline_run_id={self.pipeline_run_id}"
        try:
            settled = self.step()
        except TRANSIENT_ERRORS as error:
            if for_engine(self.engine).deterministic_statement_error(error):
                raise
            self.outage.failed(what, error)
            return False
        self.outage.recovered(what)
        return settled

    def step(self) -> bool:
        """Harvest completions, recompute readiness and dispatch; return true when settled."""
        return False if self._quiet() else self._step()

    def _step(self) -> bool:
        self._harvest()
        fences = self._observe_controls()
        if self.cancel.is_set():
            self._stop_running()
        if (
            self.cancel.is_set()
            or run_cancelled(self.engine, self.pipeline_run_id)
            or self.paused()
            or None in fences
        ):
            return not self.jobs and not any(f.running() for f in self.event_checks.values())
        if (
            not self.jobs
            and self.event_due
            and not self.event_checks
            and self.next_check_at is not None
            and self.clock.now() < self.next_check_at
            and not self.file_events.pending()
        ):
            return False
        # A handed-off trigger can fail when its child ends. See that failure before retrying
        # and settling the parent.
        waiting = check_trigger_waits(self.engine, self.pipeline_run_id, self.clock.now())
        retries = self._refresh_retries()
        skipped = [] if self.force else self.settle(self.failures_final, self.jobs.keys())
        if self.failures_final:
            self.after_failure.extend(skipped)
        state, backfill = self._load_state(retries)
        pending = [
            t
            for t in self.graph.task_ids
            if t not in self.attempted
            and (self.force or state.get(t, TaskRunState()).status not in SETTLED_STATUSES)
        ]
        ready = [
            task_id for task_id in self._ready(state, pending, retries) if task_id not in fences
        ]
        waiting.extend(due for due in retries.values() if due > self.clock.now())
        ready, waiting = self._standing(ready, waiting)
        failures_final = self.failures_final
        for task_id in ready:
            if task_id in retries and retries[task_id] > self.clock.now():
                continue
            if (
                self._handler(task_id) != Handler.EVENT_WAIT
                and self.pool.capacity().free[slot_kind(self._handler(task_id))] == 0
            ):
                continue
            decisions = self._admitted(task_id, state, backfill, failures_final, waiting)
            if decisions is None:
                continue
            if self._handler(task_id) == Handler.EVENT_WAIT:
                event = self._event_check(task_id, decisions)
                if event.next_check_at is not None:
                    waiting.append(event.next_check_at)
                    continue
                self.attempted.add(task_id)
                self.completed.add(task_id)
                continue
            self.attempted.add(task_id)
            self.failures_final = False
            logger.info("%s: dispatch %s", self.pipeline_code, self.task_codes[task_id])
            self._dispatch(
                task_id, decisions, queued=task_id in self.unclaimed or task_id in retries
            )
        self.next_check_at = min(waiting) if waiting else None
        return self._settled(pending, waiting, bool(fences), bool(skipped or ready))

    def _load_state(self, retries: Collection[int]) -> tuple[dict[int, TaskRunState], bool]:
        """Read the run as the graph sees it, with this scheduler's jobs in progress."""
        with self.engine.connect() as conn:
            state = runlog.fetch_run_state(conn, self.pipeline_run_id, self.graph.task_ids)
            backfill = runlog.fetch_run_kind(conn, self.pipeline_run_id).backfill
            self.reruns = runlog.fetch_rerun_requests(
                conn, self.pipeline_run_id, self.graph.task_ids
            )
        # Queued by a supervisor that ended, by this one as it lost the Engine DB, or by another
        # process that has yet to claim it: one claim wins, and the others observe its outcome.
        self.unclaimed = {
            t
            for t, task in state.items()
            if task.attempt_status == AttemptStatus.QUEUED
            and t not in self.jobs
            and t not in retries
        }
        # These, and tasks an operator asked to run again, read as not run until dispatched.
        self._observe_claimed(
            {
                t
                for t, task in state.items()
                if task.attempt_status in {AttemptStatus.CLAIMED, AttemptStatus.RUNNING}
                and t not in self.jobs
            }
        )
        again = self.unclaimed | (self.reruns - self.jobs.keys())
        self.attempted -= again
        self.completed -= again
        for task_id in self.unclaimed:
            del state[task_id]
        state.update({t: TaskRunState(status=RunStatus.IN_PROGRESS) for t in self.jobs})
        return state, backfill

    def _admitted(
        self,
        task_id: int,
        state: dict[int, TaskRunState],
        backfill: bool,
        failures_final: bool,
        waiting: list[datetime],
    ) -> tuple[trackers.GateDecision, ...] | None:
        """Check gates and preflight; return the decisions that admit the task, or ``None``."""
        if self.force or task_id in self.unclaimed:  # An unclaimed attempt keeps its admission.
            return ()
        admission = CrossPipelineCheck()
        if (
            self.graph.evaluate(task_id, state, failures_final=failures_final) is None
            and self.graph.node(task_id).cross
            and not backfill
        ):
            result = check_gate(
                self.engine,
                self.pipeline_run_id,
                self.pipeline_id,
                task_id=task_id,
                clock=self.clock,
                policy=self.config.dependency_gates,
                wait_seconds=self.config.limits.gate_wait_minutes * 60,
            )
            if result.next_check_at is not None:
                waiting.append(result.next_check_at)
                return None
            assert isinstance(result.check, CrossPipelineCheck)
            admission = result.check
        blocked, cross = preflight(
            self.engine,
            self.gate,
            self.pipeline_id,
            self._task_run(task_id),
            admission,
            failures_final=failures_final,
        )
        if blocked is not None:
            if task_id in self.reruns and not blocked.waiting:
                self._resolve_rerun(task_id, blocked.message)
            self.attempted.add(task_id)
            self.completed.add(task_id)
            return None
        if cross.bypassed:
            record_gate_bypass(
                self.engine,
                self.pipeline_id,
                self.pipeline_run_id,
                self.config.dependency_gates,
                cross.reasons,
                task_id=task_id,
            )
        return cross.decisions

    def _settled(
        self, pending: list[int], waiting: list[datetime], fenced: bool, made_progress: bool
    ) -> bool:
        """Finish only after a final pass through conditions that read failed tasks."""
        if self.jobs or waiting:
            return False
        if not pending:
            return True
        if fenced:
            return True
        if not self.failures_final:
            self.failures_final = True
            return False
        if made_progress:
            return False
        self.never_ready = pending
        return True

    def _standing(
        self, ready: list[int], waiting: list[datetime]
    ) -> tuple[list[int], list[datetime]]:
        """Apply standing outcomes or wait for a DRAIN pause without occupying a slot."""
        dispatch = []
        with self.engine.begin() as conn:
            standing_pauses.lock(conn, self.pipeline_id)
            effects = standing_pauses.effects(
                conn, self.pipeline_id, self.pipeline_run_id, self.clock.now()
            )
            for task_id in ready:
                pause = effects.get(task_id)
                if pause is not None:
                    standing_pauses.apply(conn, pause, self.pipeline_run_id)
                    self.attempted.add(task_id)
                    self.completed.add(task_id)
                else:
                    dispatch.append(task_id)
            if dispatch and standing_pauses.drains(conn, self.pipeline_id, self.pipeline_run_id):
                admitted = set(
                    conn.execute(
                        statement(conn, "pause_admitted_wait_tasks"),
                        {"run_id": self.pipeline_run_id},
                    ).scalars()
                )
                allowed = [task_id for task_id in dispatch if task_id in admitted]
                if len(allowed) < len(dispatch):
                    waiting.append(self.clock.now() + timedelta(seconds=ENGINE_POLL_SECONDS))
                return allowed, waiting
        return dispatch, waiting

    def _refresh_retries(self) -> dict[int, datetime]:
        """Reconsider only eligible tasks after their durable retry deadline."""
        retries, exhausted = refresh_retries(
            self.engine,
            self.config,
            self.pipeline_run_id,
            set(self.graph.task_ids) - self.jobs.keys(),
        )
        if not self.force:
            self.attempted.update(exhausted)
        for task_id in retries:
            if task_id not in self.jobs:
                self.attempted.discard(task_id)
                self.completed.discard(task_id)
        self._observe_claimed(retries.keys())
        return retries

    def _observe_claimed(self, task_ids: Collection[int]) -> None:
        """Observe attempts that an agent can claim before this scheduler has dispatched them.

        A retry is queued ahead of its dispatch, and an admission that lost the Engine DB may have
        committed all the same.
        """
        if task_ids and self.config.deployment == DeploymentTopology.CONTROLLER_AGENTS:
            for task_id, handle in restore(self.engine, self.pipeline_run_id).items():
                if task_id in task_ids:
                    self.jobs[task_id] = handle
                    self.attempted.add(task_id)
                    self.completed.discard(task_id)

    def _ready(
        self, state: dict[int, TaskRunState], pending: list[int], retries: dict[int, datetime]
    ) -> list[int]:
        """Select ready work using the same graph for normal and forced dispatch."""
        return (
            [
                t
                for t in pending
                if all(
                    e.depends_on_task_id in self.completed for e in self.graph.dependencies_of(t)
                )
            ]
            if self.force
            else [
                t
                for t in self.graph.ready(
                    {**state, **{t: TaskRunState() for t in retries}},
                    failures_final=self.failures_final,
                )
                if t in pending
            ]
        )

    def _event_check(
        self, task_id: int, decisions: tuple[trackers.GateDecision, ...]
    ) -> EventCheck:
        try:
            return self._poll_event(task_id, decisions)
        except SQLAlchemyError:
            self.failed_event_task = task_id
            raise

    def _poll_event(self, task_id: int, decisions: tuple[trackers.GateDecision, ...]) -> EventCheck:
        first = task_id not in self.sql_events
        if first:
            with self.engine.connect() as conn:
                params = fetch_task_parameters(conn, task_id)
            self.sql_events[task_id] = bool(params.get("EVENT_SQL"))
            if params.get("EVENT_FILE") and "\x00" not in params["EVENT_FILE"]:
                self.file_events.watch(task_id, params["EVENT_FILE"], self.config.host_dir)
        changed = self.file_events.changed(task_id)
        previous = self.event_due.get(task_id)
        if (
            previous
            and previous.next_check_at
            and self.clock.now() < previous.next_check_at
            and not changed
        ):
            return previous
        if not self.sql_events[task_id]:
            result = check_event(
                self.engine,
                self.config,
                self.pipeline_run_id,
                task_id,
                self.clock.now(),
                decisions=decisions,
                force_check=first or changed,
            )
            self.event_due[task_id] = result
            if result.next_check_at is None:
                self.file_events.remove(task_id)
            return result
        future = self.event_checks.get(task_id)
        if future is not None and future.done():
            del self.event_checks[task_id]
            result = future.result()
            self.event_due[task_id] = result
            return result
        if future is None:
            if self.event_executor is None:
                self.event_executor = ThreadPoolExecutor(
                    max_workers=len(self.graph.task_ids), thread_name_prefix="etl-craft-event"
                )
            self.event_checks[task_id] = self.event_executor.submit(
                contextvars.copy_context().run,
                check_event,
                self.engine,
                self.config,
                self.pipeline_run_id,
                task_id,
                self.clock.now(),
                decisions=decisions,
                cancel=self.event_stops.setdefault(task_id, threading.Event()),
            )
        return EventCheck(self.clock.now() + timedelta(seconds=0.1))

    def _handler(self, task_id: int) -> str:
        if task_id not in self.handlers:
            with self.engine.connect() as conn:
                self.handlers[task_id] = fetch_task_execution_detail(conn, task_id).handler
        return self.handlers[task_id]

    def _task_run(self, task_id: int) -> TaskRun:
        return TaskRun(
            self.pipeline_code, self.task_codes[task_id], task_id, self.pipeline_run_id, self.force
        )

    def _dispatch(
        self, task_id: int, decisions: tuple[trackers.GateDecision, ...], *, queued: bool
    ) -> None:
        """Admit the task's attempt and submit it; a task that cannot be admitted is logged.

        ``queued`` says that the step found an attempt of the task waiting: a refusal ends that
        one, and never one that another process has queued since.
        """
        code = self.task_codes[task_id]
        try:
            reconcile(self.engine, pipeline_id=self.pipeline_id)
            spec = admit_attempt(
                self.engine,
                self.config,
                TaskRun(
                    pipeline_code=self.pipeline_code,
                    task_code=code,
                    task_id=task_id,
                    pipeline_run_id=self.pipeline_run_id,
                    force=self.force,
                    decisions=decisions,
                ),
            )
        except TRANSIENT_ERRORS:
            self.attempted.discard(task_id)  # The step repeats once the Engine DB answers.
            raise
        except DrainRefusedError as error:
            logger.info("%s: held by DRAIN: %s", code, error)
            self.attempted.discard(task_id)
            return
        except StaleTransitionError as error:
            # Another process took or ended the task since this step read the run.
            logger.info("%s: not dispatched: %s", code, error)
            self.completed.add(task_id)
            return
        except (EtlCraftError, OSError, SQLAlchemyError) as error:
            reason = f"could not run: {type(error).__name__}: {error}"
            logger.error("%s: %s", code, reason)
            if task_id in self.reruns:
                self._resolve_rerun(
                    task_id, f"refused at admission: {type(error).__name__}: {error}"
                )
            with self.engine.connect() as conn:
                fences = controls.blocked(conn, self.pipeline_run_id)
            if None in fences or task_id in fences:
                self.attempted.discard(task_id)
            else:
                if queued:
                    self._refuse_queued(task_id, reason)
                self.completed.add(task_id)
            return
        self.jobs[task_id] = self.pool.submit(spec)

    def _refuse_queued(self, task_id: int, reason: str, only: int | None = None) -> None:
        """End the attempt a refused task was waiting with, or every step would refuse it again."""
        with self.engine.begin() as conn:
            controls.lock_run(conn, self.pipeline_run_id)
            for attempt in controls.scope_attempts(conn, self.pipeline_run_id, task_id):
                if attempt.status == AttemptStatus.QUEUED and only in {None, attempt.attempt_id}:
                    refuse_attempt(conn, attempt.attempt_id, reason, self.config.logs.tail_bytes)

    def _may_pass(self, error: Exception) -> bool:
        """Whether an attempt whose claim failed can wait for the next try."""
        if isinstance(error, EtlCraftError):
            return error.retryable
        return isinstance(error, TRANSIENT_ERRORS) and not for_engine(
            self.engine
        ).deterministic_statement_error(error)

    def _resolve_rerun(self, task_id: int, why: str) -> None:
        """Answer a rerun request that will not run, so it is not tried again every step."""
        with self.engine.begin() as conn:
            resolve_rerun(conn, pipeline_run_id=self.pipeline_run_id, task_id=task_id, why=why)

    def _quiet(self) -> bool:
        """Whether attempts run, nothing this process sees changed and no Engine DB read is due."""
        if (
            not self.jobs
            or self.engine_due is None
            or self.clock.now() >= self.engine_due
            or self.cancel.is_set()
            or self.file_events.pending()
            or any(check.done() for check in self.event_checks.values())
            or not (self.pool.status_reads_engine or not self._harvest())
        ):
            self.engine_due = self.clock.now() + timedelta(seconds=ENGINE_POLL_SECONDS)
            return False
        return True

    def _harvest(self) -> bool:
        """Take every ended attempt's outcome; return whether any ended. Unexpected errors raise."""
        ended = False
        for task_id, handle in list(self.jobs.items()):
            status = self.pool.status(handle)
            if status.state is HandleState.RUNNING:
                continue
            ended = True
            del self.jobs[task_id]
            self.completed.add(task_id)
            if isinstance(status.error, (EtlCraftError, OSError, SQLAlchemyError)):
                reason = f"could not run: {type(status.error).__name__}: {status.error}"
                logger.error("%s: %s", self.task_codes[task_id], reason)
                if not self._may_pass(status.error):
                    self._refuse_queued(task_id, reason, handle.attempt_id)
            elif status.error is not None:
                raise status.error
        return ended

    def _observe_controls(self) -> dict[int | None, ControlAction]:
        control_flow.advance(self.engine, self.pipeline_run_id, observed=True, config=self.config)
        with self.engine.connect() as conn:
            fences = controls.blocked(conn, self.pipeline_run_id)
        for task_id, stopped in self.event_stops.items():
            if any(
                fences.get(key) in {ControlAction.STOP, ControlAction.ABORT}
                for key in (None, task_id)
            ):
                stopped.set()
            else:
                stopped.clear()
        return fences

    def _stop_running(self) -> None:
        """Stop event checks and local tasks; agents own theirs, which the run's next owner sees."""
        for stopped in self.event_stops.values():
            stopped.set()
        if self.config.deployment == DeploymentTopology.CONTROLLER_AGENTS:
            self.jobs.clear()
        for handle in self.jobs.values():
            self.pool.cancel(handle, self.grace_seconds)

    def close(self, *, interrupted: bool = False) -> None:
        """Stop the run's task processes on interruption, then wait for every attempt to end."""
        if interrupted:
            self.cancel.set()
            self._stop_running()
        while any(self.pool.status(h).state is HandleState.RUNNING for h in self.jobs.values()):
            time.sleep(0.05)
        self.jobs.clear()
        self.file_events.close()
        if self.event_executor is not None:
            for stopped in self.event_stops.values():
                stopped.set()
            self.event_executor.shutdown(wait=True, cancel_futures=True)
        if self.own_pool is not None:
            self.own_pool.close()
