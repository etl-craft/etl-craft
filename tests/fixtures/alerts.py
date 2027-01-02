"""Real project channel metadata shared by API and browser delivery-history tests."""

from datetime import UTC, datetime

from sqlalchemy import text

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.alerts import AlertStatus
from etl_craft.core.enums import RunStatus
from etl_craft.engine import transitions
from etl_craft.engine.alert_deliveries import AlertEvent, DeliveryAttempt, append
from etl_craft.engine.alert_figures import figures
from etl_craft.engine.alert_snapshot import EndingSnapshot
from fixtures.metadata import add_task


def failed_delivery(ctx, pipeline, source):
    """Admit a real event, then append a controlled failure without contacting a receiver."""
    with acting_as(SYSTEM_ACTOR), ctx.engine.begin() as conn:
        task = add_task(conn, pipeline, "notify", "ALERT", ALERT_CHANNEL="ops", ALERT_ON="FAILURE")
        channel = conn.execute(
            text(
                "INSERT INTO CFG_ALERT_CHANNELS(PROJECT_ID,CHANNEL_NAME,CHANNEL_TYPE,URL_SECRET,"
                "SIGNING_SECRET,DEFAULT_ALERT_ON) VALUES"
                "(1,'ops','WEBHOOK','ALERT_URL','ALERT_KEY','FAILURE') RETURNING CHANNEL_ID"
            )
        ).scalar_one()
        transitions.finalize_pipeline_run(conn, source, RunStatus.FAILED)
        task_run = transitions.find_or_create_task_run(conn, task, source).task_run_id
        event = AlertEvent(source, channel, f"task:{task}:failed-fixture", "FAILURE")
        snapshot = EndingSnapshot(RunStatus.FAILED, figures([], None, None, datetime.now(UTC)))
        append(
            conn,
            source,
            event,
            AlertStatus.ADMITTED,
            DeliveryAttempt(task_run_id=task_run),
            ending_snapshot=snapshot.encode(),
        )
        append(
            conn,
            source,
            event,
            AlertStatus.FAILED,
            DeliveryAttempt(task_run_id=task_run, status_code=503),
            ending_snapshot=snapshot.encode(),
        )
    return source
