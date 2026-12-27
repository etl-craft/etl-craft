"""Append-only facts for alert deliveries."""

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.engine import Connection

from etl_craft.core.actor import current_actor
from etl_craft.core.alerts import FINAL_ALERT_TRIGGERS, AlertErrorClass, AlertStatus
from etl_craft.engine.alert_snapshot import require_ending_snapshot
from etl_craft.engine.queries import statement


@dataclass(frozen=True)
class AlertEvent:
    """The source event retains its identity across retries."""

    source_run_id: int
    channel_id: int
    event_id: str
    trigger: str
    source_task_id: int | None = None
    source_attempt_id: int | None = None


@dataclass(frozen=True)
class TaskDelivery:
    """The event and template data pinned to an ordinary run's alert task."""

    event: AlertEvent
    ending_snapshot: str | None


def task_event(conn: Connection, task_run_id: int) -> TaskDelivery | None:
    """Read the next delivery for this exact task on the run it reports on."""
    row = conn.execute(
        statement(conn, "alert_task_event"), {"task_run_id": task_run_id}
    ).one_or_none()
    if row is None:
        return None
    values = dict(row._mapping)
    snapshot = values.pop("ending_snapshot")
    return TaskDelivery(AlertEvent(**values), snapshot)


@dataclass(frozen=True)
class DeliveryAttempt:
    """One bounded send's non-secret observations."""

    number: int = 1
    task_run_id: int | None = None
    status_code: int | None = None
    error_class: str | None = None


DEFAULT_ATTEMPT = DeliveryAttempt()


@dataclass(frozen=True)
class DeliveryStamp:
    """Immutable identity of one appended delivery record."""

    delivery_id: int
    created_at: datetime


def append(
    conn: Connection,
    run_id: int,
    source: AlertEvent,
    status: AlertStatus,
    attempt: DeliveryAttempt = DEFAULT_ATTEMPT,
    *,
    ending_snapshot: str | None = None,
) -> DeliveryStamp:
    """Store only controlled status/error classes; callers never supply network text."""
    if (
        status == AlertStatus.ADMITTED
        and run_id == source.source_run_id
        and source.trigger in FINAL_ALERT_TRIGGERS
    ):
        require_ending_snapshot(ending_snapshot, source.event_id)
    actor = current_actor()
    now = datetime.now(UTC)
    delivery_id = conn.execute(
        statement(conn, "alert_delivery_insert"),
        {
            **source.__dict__,
            "run_id": run_id,
            "task_run_id": attempt.task_run_id,
            "status": status,
            "attempt_number": attempt.number,
            "status_code": attempt.status_code,
            "error_class": attempt.error_class,
            "actor": actor.name,
            "actor_kind": actor.kind,
            "now": now,
            "ending_snapshot": ending_snapshot,
        },
    ).scalar_one()
    return DeliveryStamp(int(delivery_id), now)


def refuse(conn: Connection, task_run_id: int, delivery: TaskDelivery) -> None:
    """Record that an admitted alert failed before its first send."""
    append(
        conn,
        delivery.event.source_run_id,
        delivery.event,
        AlertStatus.FAILED,
        DeliveryAttempt(task_run_id=task_run_id, error_class=AlertErrorClass.PREFLIGHT),
        ending_snapshot=delivery.ending_snapshot,
    )
