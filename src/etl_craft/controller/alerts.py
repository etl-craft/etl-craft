"""Advance admitted alert tasks independently of the data run's supervisor."""

import logging

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.enums import Handler
from etl_craft.core.faults import fault_point
from etl_craft.core.placement import slot_kind
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.execution.attempt_admission import admit_attempt
from etl_craft.execution.attempt_types import TaskRun
from etl_craft.execution.pools import ExecutionHandle, HandleState, Pool
from etl_craft.services.operations.context import OperationContext

logger = logging.getLogger(__name__)


class AlertTasks:
    """Remember submitted handles while the database owns the pending event order."""

    def __init__(self) -> None:
        """Start with the durable queue and no pool handles."""
        self.handles: dict[int, ExecutionHandle] = {}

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
            tasks = conn.execute(statement(conn, "pending_alert_tasks")).all()
        for task in tasks:
            if task.task_run_id in self.handles:
                continue
            if pool.capacity().free[slot_kind(Handler.ALERT)] == 0:
                break
            fault_point("alert.before_dispatch")
            with acting_as(SYSTEM_ACTOR), selected_project(task.project_id):
                spec = admit_attempt(
                    ctx.engine,
                    ctx.config,
                    TaskRun(
                        task.pipeline_code, task.task_code, task.task_id, task.run_id, force=False
                    ),
                )
                self.handles[task.task_run_id] = pool.submit(spec)
