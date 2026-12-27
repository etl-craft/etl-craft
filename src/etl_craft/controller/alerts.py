"""Advance admitted alert tasks independently of the data run's supervisor."""

import logging
import time
from collections.abc import Callable

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.enums import AttemptStatus, Handler, RunStatus
from etl_craft.core.errors import EtlCraftError, MetadataError, RunRefusedError
from etl_craft.core.faults import fault_point
from etl_craft.core.placement import slot_kind
from etl_craft.engine import alert_deliveries, controls, transitions
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.execution.attempt_admission import admit_attempt
from etl_craft.execution.attempt_records import refuse_attempt
from etl_craft.execution.attempt_types import TaskRun
from etl_craft.execution.pools import ExecutionHandle, HandleState, Pool
from etl_craft.services.operations.context import OperationContext

logger = logging.getLogger(__name__)

RETRY_SECONDS = 60
PATIENCE_SECONDS = 3600
"""An alert held up by a fault that may pass is tried again this often, and for this long."""

READ_AHEAD = 100
"""How many alerts are read at once, beyond the held ones."""


class AlertTasks:
    """Remember submitted handles while the database owns the pending event order."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """Start with the durable queue and no pool handles."""
        self.handles: dict[int, ExecutionHandle] = {}
        self.reported: dict[int, str] = {}
        self.clock = clock
        self.held: dict[int, tuple[float, float]] = {}  # When to try again and when to give up.

    def advance(self, ctx: OperationContext, pool: Pool) -> None:
        """Submit each alert task under its own attempt and ordinary pool limits."""
        for task_run_id, handle in tuple(self.handles.items()):
            result = pool.status(handle)
            if result.state == HandleState.RUNNING:
                continue
            del self.handles[task_run_id]
            if result.error is not None:
                logger.error("alert task_run_id=%s: %s", task_run_id, result.error)
        with ctx.engine.connect() as conn:
            query = statement(conn, "pending_alert_tasks")
            tasks = conn.execute(query, {"limit": READ_AHEAD + len(self.held)}).all()
        waiting = {task.task_run_id for task in tasks}  # An agent may have taken a held one.
        self.held = {key: held for key, held in self.held.items() if key in waiting}
        # The ones not tried yet come first, then the held one that has waited longest.
        for task in sorted(tasks, key=lambda t: self.held.get(t.task_run_id, (0.0, 0.0))[0]):
            if task.task_run_id in self.handles or self._waits(task.task_run_id):
                continue
            if pool.capacity().free[slot_kind(Handler.ALERT)] == 0:
                break
            fault_point("alert.before_dispatch")
            run = TaskRun(
                task.pipeline_code, task.task_code, task.task_id, task.run_id, force=False
            )
            with acting_as(SYSTEM_ACTOR), selected_project(task.project_id):
                try:
                    spec = admit_attempt(ctx.engine, ctx.config, run)
                except (EtlCraftError, OSError) as error:
                    if self._hold(run, task.task_run_id, error):
                        break  # Such a fault can take seconds to show; the runs come first.
                    _refuse(ctx, run, task.task_run_id, error)
                    continue
                self.held.pop(task.task_run_id, None)
                self.handles[task.task_run_id] = pool.submit(spec)

    def _waits(self, task_run_id: int) -> bool:
        return task_run_id in self.held and self.clock() < self.held[task_run_id][0]

    def _hold(self, run: TaskRun, task_run_id: int, error: Exception) -> bool:
        """Keep an alert that could start later; a wrong task or a stopped run stays refused."""
        held, now = self.held.pop(task_run_id, None), self.clock()
        give_up_at = held[1] if held else now + PATIENCE_SECONDS
        if isinstance(error, (MetadataError, RunRefusedError)) or now >= give_up_at:
            return False
        self.held[task_run_id] = (now + RETRY_SECONDS, give_up_at)
        if held is None:
            logger.warning(
                "%s.%s: an alert for run %s cannot start yet: %s: %s; trying again every %d s "
                "for %d minutes",
                run.pipeline_code,
                run.task_code,
                run.pipeline_run_id,
                type(error).__name__,
                error,
                RETRY_SECONDS,
                PATIENCE_SECONDS // 60,
            )
        return True


def _refuse(ctx: OperationContext, run: TaskRun, task_run_id: int, error: Exception) -> None:
    """End an alert that may not start; the other alerts and every run go on."""
    with ctx.engine.begin() as conn:
        controls.lock_run(conn, run.pipeline_run_id)
        active = transitions.active_attempt(conn, task_run_id)
        delivery = alert_deliveries.task_event(conn, task_run_id)
        if delivery is None or (active is not None and active.status != AttemptStatus.QUEUED):
            return  # Another process took it since the queue was read.
        reason = f"could not run: {type(error).__name__}: {error}"
        alert_deliveries.refuse(conn, task_run_id, delivery)
        if active is None:
            transitions.finish_task_run(
                conn, task_run_id, status=RunStatus.FAILED, error_message=reason
            )
        else:
            refuse_attempt(conn, active.attempt_id, reason, ctx.config.logs.tail_bytes)
    logger.error(
        "%s.%s: no %s alert for run %s: %s",
        run.pipeline_code,
        run.task_code,
        delivery.event.trigger,
        run.pipeline_run_id,
        reason,
    )
