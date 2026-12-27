"""Observe live events and admit their alert task on the source run.

A subscription covers events from the moment it took its current form: the alert task's
creation, or the latest change to its ``ALERT_CHANNEL``/``ALERT_ON`` or to its channel. Adding
an alert, or re-enabling a channel, never replays the pipeline's history. ``SLA_BREACH`` is
admitted only where ``Orchestration.Enforce_sla`` is on, so each environment decides whether a
missed SLA alerts.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy.engine import Connection, Row

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.alerts import FINAL_ALERT_TRIGGERS, AlertStatus, AlertTrigger, triggers
from etl_craft.core.enums import YesNo
from etl_craft.core.errors import MetadataError
from etl_craft.core.time import as_utc
from etl_craft.engine import transitions
from etl_craft.engine.alert_deliveries import AlertEvent, DeliveryAttempt, append
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.engine.repository.tasks import fetch_task_parameters
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.recording import report_wrong_setting

ADMISSION_BATCH = 100


def admit_pending(
    ctx: OperationContext,
    now: datetime | None = None,
    *,
    reported: dict[int, str] | None = None,
) -> tuple[int, ...]:
    """Commit live event receipts on their exact runs without contacting the receiver.

    An alert task whose settings are wrong sends nothing: its error is logged and recorded, unless
    ``reported`` already holds it, and the alerts of other tasks and projects go on.
    """
    now = now or datetime.now(UTC)
    reported = {} if reported is None else reported
    admitted: list[int] = []
    with ctx.engine.connect() as conn:
        subscriptions = conn.execute(statement(conn, "alert_subscriptions")).all()
    for gone in reported.keys() - {subscription.task_id for subscription in subscriptions}:
        del reported[gone]
    for subscription in subscriptions:
        try:
            with (
                acting_as(SYSTEM_ACTOR),
                selected_project(subscription.project_id),
                ctx.engine.begin() as conn,
            ):
                _admit(conn, ctx, subscription, now, admitted)
        except MetadataError as error:
            message = f"{subscription.pipeline_code}.{subscription.task_code}: no alerts: {error}"
            report_wrong_setting(ctx, subscription, message, reported)
        else:
            reported.pop(subscription.task_id, None)
        if len(admitted) >= ADMISSION_BATCH:
            break
    return tuple(admitted)


def _admit(
    conn: Connection,
    ctx: OperationContext,
    subscription: Row[tuple[object, ...]],
    now: datetime,
    admitted: list[int],
) -> None:
    """Admit one alert task's new events, up to the batch limit."""
    conn.execute(
        statement(conn, "run_overrides_lock"), {"project_id": subscription.project_id}
    ).one()
    params = fetch_task_parameters(conn, subscription.task_id)
    channel = conn.execute(
        statement(conn, "alert_channel"),
        {
            "project_id": subscription.project_id,
            "channel_name": subscription.channel_name,
        },
    ).one_or_none()
    if channel is None:
        raise MetadataError(
            f"ALERT_CHANNEL={subscription.channel_name!r} is missing; expected a project "
            "channel; ask an administrator to configure it"
        )
    if channel.active_flag != YesNo.YES:
        return
    since = _subscribed_at(subscription)
    for selector in triggers(params.get("ALERT_ON", channel.default_alert_on)):
        if selector in FINAL_ALERT_TRIGGERS:
            continue
        if selector == AlertTrigger.SLA_BREACH and not ctx.config.limits.enforce_sla:
            continue
        minutes = int(selector.rsplit("_", 1)[1]) if selector.startswith("GATE_WAIT_OVER_") else 0
        prefix = f"task:{subscription.task_id}:channel:{channel.channel_id}:{selector}:"
        events = conn.execute(
            statement(conn, "alert_events"),
            {
                "pipeline_id": subscription.pipeline_id,
                "channel_id": channel.channel_id,
                "selector": selector,
                "gate_before": now - timedelta(minutes=minutes),
                "event_prefix": prefix,
                "since": since,
            },
        ).all()
        for row in events:
            run_id = row.source_run_id
            task_run = transitions.find_or_create_task_run(
                conn, subscription.task_id, run_id
            ).task_run_id
            source = AlertEvent(
                row.source_run_id,
                channel.channel_id,
                row.event_id,
                selector,
                row.source_task_id,
                row.source_attempt_id,
            )
            append(
                conn,
                run_id,
                source,
                AlertStatus.ADMITTED,
                DeliveryAttempt(task_run_id=task_run),
            )
            admitted.append(run_id)
            if len(admitted) >= ADMISSION_BATCH:
                return


def _subscribed_at(subscription: Row[tuple[object, ...]]) -> datetime:
    """Return when the current task and channel subscription became effective."""
    return max(
        as_utc(value)
        for value in (
            subscription.task_created,
            subscription.subscription_changed,
            subscription.channel_changed,
        )
        if value is not None
    )
