"""Capture final alert data in the transaction that ends a whole pipeline run."""

from sqlalchemy.engine import Connection

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.alerts import AlertStatus, AlertTrigger, triggers
from etl_craft.core.enums import Handler, RunStatus, SlaStatus, YesNo
from etl_craft.core.time import as_utc
from etl_craft.engine.alert_deliveries import AlertEvent, DeliveryAttempt, append, task_event
from etl_craft.engine.alert_figures import figures
from etl_craft.engine.alert_snapshot import EndingSnapshot
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.runs import TaskStatus, fetch_task_statuses_for_run
from etl_craft.engine.run_definitions import for_run


def record_ending(conn: Connection, run_id: int, status: str) -> None:
    """Freeze one renderable status delivery for each matching end alert."""
    from etl_craft.engine.transitions import find_or_create_task_run, finish_task_run

    row = conn.execute(statement(conn, "alert_source"), {"source_run_id": run_id}).one()
    if row.task_selection is not None or row.end_date is None:
        return
    end = as_utc(row.end_date)
    with for_run(conn, run_id), acting_as(SYSTEM_ACTOR):
        subscriptions = conn.execute(
            statement(conn, "alert_ending_tasks"),
            {"pipeline_id": row.pipeline_id, "project_id": row.project_id},
        ).all()
        if not subscriptions:
            return
        statuses = fetch_task_statuses_for_run(conn, row.pipeline_id, run_id)
        trigger = _trigger(status, row.sla_status, statuses)
        start = None if row.start_date is None else as_utc(row.start_date)
        snapshot = EndingSnapshot(row.status, figures(statuses, start, end, end)).encode()
        for sub in subscriptions:
            task_run = find_or_create_task_run(conn, sub.task_id, run_id).task_run_id
            if (
                trigger is None
                or sub.channel_active != YesNo.YES
                or trigger not in triggers(sub.selectors)
            ):
                if task_event(conn, task_run) is None:
                    finish_task_run(conn, task_run, status=RunStatus.SKIPPED)
                continue
            identity = (
                f"task:{sub.task_id}:channel:{sub.channel_id}:{trigger}:"
                f"ending:{run_id}:{end.isoformat()}"
            )
            if conn.execute(
                statement(conn, "alert_ending_recorded"),
                {"channel_id": sub.channel_id, "event_id": identity},
            ).first():
                continue
            append(
                conn,
                run_id,
                AlertEvent(run_id, sub.channel_id, identity, trigger),
                AlertStatus.ADMITTED,
                DeliveryAttempt(task_run_id=task_run),
                ending_snapshot=snapshot,
            )


def _trigger(status: str, sla_status: str | None, tasks: list[TaskStatus]) -> AlertTrigger | None:
    """Classify the committed run using its finalized non-alert work."""
    if status == RunStatus.FAILED:
        return AlertTrigger.FAILURE
    if status != RunStatus.SUCCESS:
        return None
    if sla_status == SlaStatus.BREACHED or any(
        task.handler != Handler.ALERT
        and (task.status != RunStatus.SUCCESS or task.error_message or task.attempt_count > 1)
        for task in tasks
    ):
        return AlertTrigger.COMPLETED_WITH_ERRORS
    return AlertTrigger.SUCCESS
