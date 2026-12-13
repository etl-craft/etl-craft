"""One server-owned delivery operation for local and agent alert tasks, for every channel kind."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import ssl
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from http.client import HTTPException
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from sqlalchemy.engine import Connection, Row

from etl_craft.config.resolve import check_channel_secret, resolve_named_secret
from etl_craft.core.actor import acting_as
from etl_craft.core.alerts import (
    FINAL_ALERT_TRIGGERS,
    HTTP_TIMEOUT,
    RETRY_DELAYS,
    AlertErrorClass,
    AlertKind,
    AlertStatus,
    AlertTrigger,
)
from etl_craft.core.enums import ApiRole, Handler, RunStatus, YesNo
from etl_craft.core.errors import (
    ConfigurationError,
    EtlCraftError,
    HandlerError,
    MetadataError,
    PermissionDeniedError,
    StaleTransitionError,
)
from etl_craft.core.faults import fault_point
from etl_craft.core.redaction import mask, registering
from etl_craft.core.time import as_utc
from etl_craft.engine.alert_channels import AlertChannel
from etl_craft.engine.alert_deliveries import (
    AlertEvent,
    DeliveryAttempt,
    DeliveryStamp,
    TaskDelivery,
    append,
    event,
    task_event,
)
from etl_craft.engine.alert_figures import RunFigures, figures
from etl_craft.engine.alert_snapshot import EndingSnapshot
from etl_craft.engine.alerts import read_alert
from etl_craft.engine.environment import project_environment
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.engine.repository.runs import fetch_task_statuses_for_run
from etl_craft.handlers.alert_message import (
    Failure,
    Handoff,
    Message,
    compose,
    run_status,
)
from etl_craft.handlers.email_context import appearance, email_context
from etl_craft.handlers.email_templates import render
from etl_craft.handlers.mail import parse_recipients, send_email
from etl_craft.handlers.registry import HandlerResult, TaskContext
from etl_craft.services.operations.context import OperationContext

logger = logging.getLogger(__name__)


class NoRedirect(HTTPRedirectHandler):
    """Never forward a secret URL's payload or headers to a redirected destination."""

    def redirect_request(
        self, req: object, fp: object, code: int, msg: str, headers: object, newurl: str
    ) -> None:
        """Refuse redirect forwarding, including an HTTPS target."""
        return None


def post(
    url: str, body: bytes, headers: dict[str, str]
) -> tuple[int | None, AlertErrorClass | None]:
    """Discard response bodies and exception text at the network boundary."""
    opener = build_opener(NoRedirect(), HTTPSHandler(context=ssl.create_default_context()))
    try:
        with opener.open(
            Request(url, body, headers, method="POST"), timeout=HTTP_TIMEOUT
        ) as response:
            return response.status, None
    except HTTPError as error:
        code = error.code
        error.close()
        return code, AlertErrorClass.HTTP
    except (URLError, OSError, HTTPException, UnicodeError):
        return None, AlertErrorClass.TRANSPORT


def credentials(ctx: OperationContext, task: TaskContext, channel: AlertChannel) -> tuple[str, str]:
    """Resolve only references authorized by the administrator-owned channel."""
    if channel.url_secret is None or channel.signing_secret is None:
        raise ConfigurationError(
            f"channel {channel.channel_name}: kind={channel.kind} without URL_SECRET and "
            "SIGNING_SECRET; expected both variable names; set the channel again with them"
        )
    names = (channel.url_secret, channel.signing_secret)
    values = []
    for name in names:
        check_channel_secret(ctx.config, f"channel {channel.channel_name}", name)
        try:
            value = (
                resolve_named_secret(ctx.config, name)
                if task._channel_values is None
                else task._channel_values.get(name)
            )
            if value is None:
                raise ConfigurationError(f"channel secret variable {name} is missing")
            values.append(value)
        except EtlCraftError:
            raise ConfigurationError(
                f"channel {channel.channel_name}, variable {name}: missing or empty; "
                "expected a configured secret variable; set it in the secret source"
            ) from None
    url, key = values
    try:
        address = urlsplit(url)
        _ = address.port
    except ValueError:
        raise ConfigurationError(
            f"channel {channel.channel_name}, variable {channel.url_secret}: invalid endpoint; "
            "expected an HTTPS URL with a valid port; correct the secret variable"
        ) from None
    if address.scheme != "https" or not address.hostname or address.username or address.password:
        raise ConfigurationError(
            f"channel {channel.channel_name}, variable {channel.url_secret}: invalid endpoint; "
            "expected an HTTPS URL without userinfo; correct the secret variable"
        )
    try:
        key_bytes = key.encode()
    except UnicodeError:
        raise ConfigurationError(
            f"channel {channel.channel_name}, variable {channel.signing_secret}: invalid UTF-8; "
            "expected a UTF-8 key of at least 32 bytes; replace the secret variable"
        ) from None
    if len(key_bytes) < 32:
        raise ConfigurationError(
            f"channel {channel.channel_name}, variable {channel.signing_secret}: short key; "
            "expected at least 32 bytes; replace the secret variable"
        )
    return url, key


def _authorized(ctx: OperationContext, task: TaskContext) -> None:
    """Only the server's own ALERT operation, or the agent holding this attempt, may send."""
    if ctx.role not in {ApiRole.ADMIN, ApiRole.AGENT} or task.handler != Handler.ALERT:
        raise PermissionDeniedError(
            f"alert task {task.task_code}: role={ctx.role}, handler={task.handler}; expected the "
            "server-owned ALERT operation; dispatch the recorded alert task"
        )
    if ctx.role == ApiRole.AGENT and (
        task.attempt_id is None or ctx.credential_attempt_id != task.attempt_id
    ):
        raise PermissionDeniedError(
            "alert task: mismatched credential attempt; use the exact admitted claim"
        )


def _condition_event(task: TaskContext, channel_id: int) -> AlertEvent:
    """Return a condition alert's event: its own run, once per task and channel."""
    return AlertEvent(
        task.pipeline_run_id,
        channel_id,
        f"task:{task.task_id}:channel:{channel_id}:{AlertTrigger.CONDITION}:"
        f"run:{task.pipeline_run_id}",
        AlertTrigger.CONDITION,
    )


def _source(
    conn: Connection, task: TaskContext, admission: TaskDelivery | None
) -> tuple[AlertEvent | None, EndingSnapshot | None, str | None]:
    """Read the task's next durable ending, its legacy admission, or its condition."""
    if admission is not None:
        source = admission.event
        snapshot = (
            EndingSnapshot.read(admission.ending_snapshot, source.event_id)
            if source.trigger in FINAL_ALERT_TRIGGERS
            else None
        )
        return source, snapshot, None
    legacy = event(conn, task.pipeline_run_id)
    if legacy is not None:
        return legacy, None, None
    condition = conn.execute(
        statement(conn, "alert_condition"),
        {"run_id": task.pipeline_run_id, "task_id": task.task_id},
    ).scalar_one_or_none()
    return None, None, condition


def deliver(ctx: OperationContext, task: TaskContext) -> HandlerResult:
    """Send an admitted event alert or a condition alert whose recorded condition was met."""
    _authorized(ctx, task)
    with ctx.engine.connect() as conn:
        admission = task_event(conn, task.task_run_id)
    try:
        prepared = _prepare_delivery(ctx, task, admission)
    except (ConfigurationError, HandlerError, MetadataError):
        if admission is not None and task.attempt_id is not None:
            with acting_as(ctx.actor), ctx.engine.begin() as conn:
                _check_fence(conn, ctx, task)
                append(
                    conn,
                    task.pipeline_run_id,
                    admission.event,
                    AlertStatus.FAILED,
                    DeliveryAttempt(
                        task_run_id=task.task_run_id, error_class=AlertErrorClass.PREFLIGHT
                    ),
                    ending_snapshot=admission.ending_snapshot,
                )
        raise
    if isinstance(prepared, HandlerResult):
        return prepared
    return _attempts(*prepared)


def _prepare_delivery(
    ctx: OperationContext, task: TaskContext, admission: TaskDelivery | None
) -> HandlerResult | tuple[Delivery, Sequence[Row[tuple[object, ...]]]]:
    """Resolve the exact source and render an alert before starting transport."""
    with acting_as(ctx.actor), ctx.engine.connect() as conn:
        source, snapshot, condition = _source(conn, task, admission)
        if source is None and condition is None:
            return HandlerResult(variables={"ALERT_SENT": False, "REASON": "no pending alert"})
        source_run_id = task.pipeline_run_id if source is None else source.source_run_id
        row = conn.execute(
            statement(conn, "alert_source"), {"source_run_id": source_run_id}
        ).one_or_none()
        if row is None:
            raise HandlerError(
                f"alert task {task.task_code} on run {task.pipeline_run_id}: "
                f"source run {source_run_id} is missing; expected retained event history; "
                "restore the run history"
            )
        ctx, source, channel = _channel(conn, ctx, task, source)
        previous = conn.execute(
            statement(conn, "alert_delivery_attempts"),
            {"channel_id": source.channel_id, "event_id": source.event_id},
        ).all()
        with selected_project(ctx.project_id):
            statuses = (
                fetch_task_statuses_for_run(conn, row.pipeline_id, row.run_id)
                if snapshot is None
                else ()
            )
            handoff = _handoff(conn, row)
    start, end = (None if v is None else as_utc(v) for v in (row.start_date, row.end_date))
    run = figures(statuses, start, end, datetime.now(UTC)) if snapshot is None else snapshot.figures
    status = row.status if snapshot is None else snapshot.status
    if any(item.status == AlertStatus.SENT for item in previous):
        return HandlerResult(variables={"ALERT_SENT": True})
    message = compose(
        task.task_params,
        {
            "trigger": source.trigger,
            "status": str(status),
            "pipeline_id": str(row.pipeline_id),
            "pipeline_run_id": str(row.run_id),
            "task_run_id": str(task.task_run_id),
            "pipeline_code": row.pipeline_code,
            "task_code": task.task_code,
            "error_message": _ending_error(snapshot, row.error_message),
            "condition": condition or "",
            **run.tokens(),
        },
        handoff,
    )
    outgoing = Outgoing(source, row, message, run, handoff, status, snapshot is not None)
    ending_snapshot = None if admission is None else admission.ending_snapshot
    if channel.kind == AlertKind.EMAIL:
        sender = Sender(
            _email(ctx, task, channel, outgoing), "a relay acceptance", AlertStatus.SENDING
        )
    else:
        url, key = credentials(ctx, task, channel)
        with registering(url, key):
            body = _https_body(ctx, task, channel.kind, outgoing)

        def send(_: str | None) -> tuple[int | None, AlertErrorClass | None]:
            with registering(url, key):
                return _post_signed(url, key, body)

        sender = Sender(send, "an HTTPS 2xx response")
    return Delivery(ctx, task, source, channel.channel_name, sender, ending_snapshot), previous


def _channel(
    conn: Connection, ctx: OperationContext, task: TaskContext, source: AlertEvent | None
) -> tuple[OperationContext, AlertEvent, AlertChannel]:
    """Resolve the server-owned channel in the source run's project."""
    project_id = conn.execute(
        statement(conn, "pipeline_project_id"), {"pipeline_id": task.pipeline_id}
    ).scalar_one()
    ctx = replace(ctx, project_id=int(project_id))
    with selected_project(ctx.project_id):
        channel = conn.execute(
            statement(conn, "alert_channel"),
            {"channel_name": task.task_params["ALERT_CHANNEL"]},
        ).one_or_none()
    if source is None and channel is not None:
        source = _condition_event(task, channel.channel_id)
    if (
        channel is None
        or source is None
        or channel.channel_id != source.channel_id
        or channel.active_flag != YesNo.YES
    ):
        raise HandlerError(
            f"alert task {task.task_code} on run {task.pipeline_run_id}: "
            "channel is missing or inactive; expected its admitted project channel; "
            "restore the channel before retrying"
        )
    return ctx, source, AlertChannel(**channel._mapping)


@dataclass(frozen=True)
class Outgoing:
    """What one alert says: its event, the source run's row, the message and the run's figures."""

    source: AlertEvent
    row: Row[Any]
    message: Message
    run: RunFigures
    handoff: Handoff
    status: str
    frozen: bool


def _ending_error(snapshot: EndingSnapshot | None, current: str | None) -> str:
    """Take errors from the captured task table for a committed ending."""
    if snapshot is None:
        return current or ""
    return next((str(row["error"]) for row in snapshot.figures.tasks if row["error"]), "")


def _handoff(conn: Connection, row: Row[Any]) -> Handoff:
    """Read the environment and the source run's latest failed attempt for the handoff."""
    _, environment = project_environment(conn)
    failed = conn.execute(
        statement(conn, "alert_source_failure"), {"source_run_id": row.run_id}
    ).one_or_none()
    return Handoff(
        environment,
        None if failed is None else Failure(**failed._mapping),
        None if row.sla_in_hours is None else float(row.sla_in_hours),
        row.sla_status,
        row.start_date,
    )


def links(project: str, pipeline: str, run_id: int) -> dict[str, str]:
    """Return server-relative UI paths; the receiver joins them to the address it already uses.

    No address is taken from configuration, a request's Host or forwarding headers.
    """
    base = f"/ui/projects/{quote(project, safe='')}"
    code = quote(pipeline, safe="")
    return {
        "run": f"{base}/runs/{code}/{run_id}",
        "audit": f"{base}/pipelines/{code}?tab=audit",
        "deliveries": f"{base}/pipelines/{code}?tab=overview",
    }


def _https_body(ctx: OperationContext, task: TaskContext, kind: AlertKind, out: Outgoing) -> bytes:
    """Return the exact bytes a webhook or Slack receiver is sent, with secrets masked."""
    source, row, message, run = out.source, out.row, out.message, out.run
    if kind == AlertKind.SLACK:
        payload: object = {
            "text": mask(f"{message.subject}\n{message.body}"),
            "link_names": False,
            "unfurl_links": False,
            "unfurl_media": False,
        }
    else:
        payload = mask(
            {
                "schema": "etl-craft/alert/1",
                "event_id": source.event_id,
                "trigger": source.trigger,
                "subject": message.subject,
                "body": message.body,
                "run": {"id": row.run_id, "label": row.run_label},
                "task": {
                    "alert": task.task_code,
                    "source_task_id": source.source_task_id,
                    "source_attempt_id": source.source_attempt_id,
                },
                "status": out.status,
                "error": row.error_message,
                "statistics": run.document(),
                "tasks": list(run.tasks),
                "tasks_more": run.tasks_more,
                "pipeline": {"id": row.pipeline_id, "code": row.pipeline_code},
                **out.handoff.document(),
                "links": links(ctx.project, row.pipeline_code, row.run_id),
            }
        )
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()


def _email(
    ctx: OperationContext, task: TaskContext, channel: AlertChannel, out: Outgoing
) -> Callable[[str | None], tuple[int | None, AlertErrorClass | None]]:
    """Render the whole email before the first attempt; each attempt only hands it to the relay."""
    source, row, message, run = out.source, out.row, out.message, out.run
    if ctx.config.email is None:
        raise ConfigurationError(
            f"channel {channel.channel_name}: kind=EMAIL, but craft-connector.yml has no "
            "Orchestration Email block; expected the relay's host, port and from address; add it"
        )
    recipients = parse_recipients(channel.recipients, f"channel {channel.channel_name} RECIPIENTS")
    with selected_project(ctx.project_id), ctx.engine.connect() as conn:
        state = read_alert(
            conn,
            row.pipeline_id,
            row.run_id,
            task.task_params.get("EMAIL_PIPELINES"),
        )
    data = email_context(
        state, pipeline=row.pipeline_code, status=run_status(source.trigger, out.status)
    )
    rows = [{**entry, **appearance(str(entry["status"]))} for entry in run.tasks]
    if out.frozen:
        data.update(errors=[entry["error"] for entry in rows if entry["error"]], watched_tasks=rows)
    subject = message.subject
    data.update(
        subject=subject,
        body=message.body,
        task={
            "code": task.task_code,
            "run_id": task.task_run_id,
            "status": RunStatus.IN_PROGRESS,
            "attempt": task.attempt,
        },
        recipients=recipients,
        recipient_reason=f"channel {channel.channel_name}",
        statistics=run.document(),
        tasks=rows,
        tasks_more=run.tasks_more,
    )
    html = render(ctx.config, task.task_params.get("EMAIL_TEMPLATE"), data)
    text = render(ctx.config, task.task_params.get("EMAIL_TEMPLATE_TEXT"), data, text=True)

    def send(message_id: str | None) -> tuple[int | None, AlertErrorClass | None]:
        try:
            fault_point("alert.before_smtp_send")
            send_email(ctx.config, recipients, subject, html, body_text=text, message_id=message_id)
            fault_point("alert.after_smtp_acceptance")
        except HandlerError as error:
            logger.error("channel %s: %s", channel.channel_name, error)
            return None, AlertErrorClass.TRANSPORT
        return None, None

    return send


def _post_signed(url: str, key: str, body: bytes) -> tuple[int | None, AlertErrorClass | None]:
    timestamp = str(int(datetime.now(UTC).timestamp()))
    signature = hmac.new(key.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return post(
        url,
        body,
        {
            "Content-Type": "application/json",
            "X-ETL-Craft-Timestamp": timestamp,
            "X-ETL-Craft-Signature": "v1=" + signature,
        },
    )


@dataclass(frozen=True)
class Sender:
    """One delivery attempt for a channel kind, and what success looks like for it."""

    send: Callable[[str | None], tuple[int | None, AlertErrorClass | None]]
    expected: str
    start_status: AlertStatus = AlertStatus.STARTED


@dataclass(frozen=True)
class Delivery:
    """Only the active operation holds the resolved credentials, inside its sender."""

    ctx: OperationContext
    task: TaskContext
    source: AlertEvent
    channel_name: str
    sender: Sender
    ending_snapshot: str | None


def _attempts(delivery: Delivery, previous: Sequence[Row[tuple[object, ...]]]) -> HandlerResult:
    ctx, task, channel_name = delivery.ctx, delivery.task, delivery.channel_name
    last = previous[-1] if previous else None
    if last is not None and last.status == AlertStatus.FAILED:
        raise HandlerError(
            f"channel {channel_name}: recorded delivery failed; "
            "expected a new event after receiver repair"
        )
    first = _next_send(delivery, last)
    identity = (
        DeliveryStamp(previous[0].delivery_id, as_utc(previous[0].created_at)) if previous else None
    )
    for number in range(first, 5):
        if number > 1 and (ctx.shutdown or threading.Event()).wait(RETRY_DELAYS[number - 2]):
            raise HandlerError(
                f"channel {channel_name}: delivery stopped; "
                "restart the controller or agent to resume the alert"
            )
        started = _record(
            delivery, delivery.sender.start_status, DeliveryAttempt(number, task.task_run_id)
        )
        identity = identity or started
        message_id = (
            _message_id(delivery.source, identity)
            if delivery.sender.start_status == AlertStatus.SENDING
            else None
        )
        code, error = delivery.sender.send(message_id)
        sent = error is None and (code is None or 200 <= code < 300)
        retry = error is not None or code in (408, 429) or (code is not None and code >= 500)
        status = (
            AlertStatus.SENT
            if sent
            else AlertStatus.RETRY
            if retry and number < 4
            else AlertStatus.FAILED
        )
        _record(delivery, status, DeliveryAttempt(number, task.task_run_id, code, error))
        if sent:
            return HandlerResult(variables={"ALERT_SENT": True})
        logger.error(
            "channel %s: delivery attempt %d status=%s HTTP=%s; inspect the alert task",
            channel_name,
            number,
            status,
            code,
        )
        if status == AlertStatus.FAILED:
            break
    raise HandlerError(
        f"channel {channel_name}: delivery failed; expected {delivery.sender.expected}; "
        "repair the receiver and submit a new alert event"
    )


def _require_live_agent(conn: Connection, ctx: OperationContext) -> None:
    """Refuse a revoked agent before resolving or using server-owned credentials."""
    agent = conn.execute(
        statement(conn, "agent_get"), {"agent_id": ctx.credential_token_id}
    ).one_or_none()
    if agent is None or not agent.credential_live:
        raise PermissionDeniedError(
            f"agent {ctx.credential_token_id}: alert delivery requires a live credential; "
            "stop the child and issue a valid agent token"
        )


def _next_send(delivery: Delivery, last: Row[tuple[object, ...]] | None) -> int:
    """Audit an uncertain handoff and resume its slot, even at the retry limit."""
    if last is None:
        return 1
    number = int(last.attempt_number)
    if last.status == AlertStatus.SENDING:
        _record(
            delivery,
            AlertStatus.RETRY,
            DeliveryAttempt(
                number, delivery.task.task_run_id, error_class=AlertErrorClass.UNCERTAIN_SEND
            ),
        )
        return number
    if last.status == AlertStatus.STARTED or last.error_class == AlertErrorClass.UNCERTAIN_SEND:
        return number
    return number + 1


def _message_id(event: AlertEvent, identity: DeliveryStamp) -> str:
    """Derive a stable mail header from the first durable record of this send."""
    key = (
        f"{event.event_id}:{event.channel_id}:{identity.delivery_id}:"
        f"{identity.created_at.isoformat()}"
    )
    return f"<{hashlib.sha256(key.encode()).hexdigest()}@alerts.etl-craft.invalid>"


def _check_fence(conn: Connection, ctx: OperationContext, task: TaskContext) -> None:
    """Keep writes tied to the active task attempt and its current owner."""
    if ctx.role == ApiRole.AGENT:
        _require_live_agent(conn, ctx)
    if task.attempt_id is not None:
        found = conn.execute(
            statement(conn, "alert_attempt_fence"),
            {
                "attempt_id": task.attempt_id,
                "task_run_id": task.task_run_id,
                "owner": task.owner,
                "now": datetime.now(UTC),
            },
        ).one_or_none()
        if found is None:
            raise StaleTransitionError(
                f"alert attempt {task.attempt_id}: claim is not live; expected its current "
                "owner and lease; stop this task and reconcile before retrying"
            )


def _record(delivery: Delivery, status: AlertStatus, attempt: DeliveryAttempt) -> DeliveryStamp:
    task, ctx = delivery.task, delivery.ctx
    with acting_as(ctx.actor), ctx.engine.begin() as conn:
        _check_fence(conn, ctx, task)
        return append(
            conn,
            task.pipeline_run_id,
            delivery.source,
            status,
            attempt,
            ending_snapshot=delivery.ending_snapshot,
        )
