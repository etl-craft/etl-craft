"""What an alert says: one subject and body for every channel kind, and the email around them.

``ALERT_SUBJECT`` and ``ALERT_BODY`` may use ``$$trigger`` (the event: ``FAILURE``,
``SUCCESS``, ``COMPLETED_WITH_ERRORS``, ``SLA_BREACH``, ``LOST``, ``GATE_WAIT_OVER_<n>``, or
``CONDITION`` for a condition alert), ``$$condition`` (a condition alert's condition and the
values that made it true; empty for event alerts),
``$$status`` (the source run's status), ``$$pipeline_id``, ``$$pipeline_run_id`` (the source
run), ``$$task_run_id`` (this alert task's run), ``$$pipeline_code``, ``$$task_code`` and
``$$error_message``, and the source run's figures: ``$$duration``, ``$$tasks_succeeded``,
``$$tasks_failed``, ``$$tasks_skipped``, ``$$rows_read``, ``$$rows_written`` and
``$$rows_rejected``. A count no task recorded reads ``not recorded``, never ``0``. Any other
``$$`` token is refused. Email channels also read ``EMAIL_TEMPLATE``, ``EMAIL_TEMPLATE_TEXT``
and ``EMAIL_PIPELINES``.

Every subject starts with the project's environment, ``[PRODUCTION]`` for production. The
incident handoff adds the failing attempt's identity, failure class, error class and recorded
error code, and the SLA deadline; it never carries row data, SQL text or parameter values.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from etl_craft.core.alerts import AlertKind, AlertTrigger
from etl_craft.core.enums import Handler, RunStatus
from etl_craft.core.environment import Environment
from etl_craft.core.errors import HandlerError
from etl_craft.core.text import TOKEN
from etl_craft.core.time import as_utc, duration_text, elapsed_seconds
from etl_craft.engine.repository.runs import TaskStatus
from etl_craft.handlers.mail import safe_subject

TOKENS = (
    "trigger",
    "status",
    "pipeline_id",
    "pipeline_run_id",
    "task_run_id",
    "pipeline_code",
    "task_code",
    "error_message",
    "condition",
    "duration",
    "tasks_succeeded",
    "tasks_failed",
    "tasks_skipped",
    "rows_read",
    "rows_written",
    "rows_rejected",
)
EMAIL_PARAMETERS = frozenset({"EMAIL_TEMPLATE", "EMAIL_TEMPLATE_TEXT", "EMAIL_PIPELINES"})
PARAMETERS = frozenset(
    {"ALERT_CHANNEL", "ALERT_ON", "ALERT_SUBJECT", "ALERT_BODY", *EMAIL_PARAMETERS}
)
"""The task parameters an alert task reads."""

DEFAULT_SUBJECT = "$$pipeline_code: $$trigger · run $$pipeline_run_id"
DEFAULT_BODY = (
    "Run $$pipeline_run_id of $$pipeline_code ended the event $$trigger ($$status).\n"
    "$$duration · tasks: $$tasks_succeeded succeeded, $$tasks_failed failed, $$tasks_skipped "
    "skipped · rows read $$rows_read, written $$rows_written, rejected $$rows_rejected"
)
CONDITION_BODY = (
    "Run $$pipeline_run_id of $$pipeline_code ($$status): $$condition.\n"
    "$$duration · tasks: $$tasks_succeeded succeeded, $$tasks_failed failed, $$tasks_skipped "
    "skipped · rows read $$rows_read, written $$rows_written, rejected $$rows_rejected"
)
TASK_ROWS = 50
"""The most tasks an alert lists; the rest are counted."""


@dataclass(frozen=True)
class Message:
    """The words every channel kind sends."""

    subject: str
    body: str


@dataclass(frozen=True)
class Failure:
    """The source run's latest failed attempt, by identity and class only."""

    task_code: str
    attempt_id: int
    attempt_number: int
    status: str
    failure_class: str
    error_class: str | None
    failure_code: str | None


@dataclass(frozen=True)
class Handoff:
    """What an operator needs to pick up an incident, without data, SQL or parameter values."""

    environment: Environment
    failure: Failure | None
    sla_hours: float | None
    sla_status: str | None
    start: datetime | None

    @property
    def deadline(self) -> datetime | None:
        """Return when the run's SLA ends: its start plus the pipeline's ``SLA_IN_HOURS``."""
        if self.sla_hours is None or self.start is None:
            return None
        return as_utc(self.start) + timedelta(hours=float(self.sla_hours))

    def subject(self, subject: str) -> str:
        """Prefix the subject with the environment, so production reads first."""
        return safe_subject(f"[{self.environment.label.split(' · ')[0]}] {subject}")

    def lines(self) -> list[str]:
        """Return the lines the built-in body adds below the run's figures."""
        lines = [f"Environment: {self.environment.label}"]
        if (failure := self.failure) is not None:
            classes = ", ".join(
                part
                for part in (failure.failure_class, failure.error_class, failure.failure_code)
                if part
            )
            lines.append(
                f"Failed: {failure.task_code} try {failure.attempt_number} "
                f"(attempt {failure.attempt_id}, {failure.status}): {classes}"
            )
        if (deadline := self.deadline) is not None:
            verdict = f" ({self.sla_status})" if self.sla_status else ""
            lines.append(f"SLA deadline: {deadline:%Y-%m-%d %H:%M} UTC{verdict}")
        return lines

    def document(self) -> dict[str, object]:
        """Return the handoff for webhook payloads, with absent values as ``None``."""
        failure = self.failure
        deadline = self.deadline
        return {
            "environment": {
                "type": self.environment.type,
                "name": self.environment.name,
                "label": self.environment.label,
            },
            "failure": None
            if failure is None
            else {
                "task": failure.task_code,
                "attempt_id": failure.attempt_id,
                "attempt_number": failure.attempt_number,
                "status": failure.status,
                "failure_class": failure.failure_class,
                "error_class": failure.error_class,
                "code": failure.failure_code,
            },
            "sla": None
            if deadline is None
            else {
                "hours": float(self.sla_hours) if self.sla_hours is not None else None,
                "deadline": deadline.isoformat(),
                "status": self.sla_status,
            },
        }


@dataclass(frozen=True)
class RunFigures:
    """What the source run moved and how long it took; ``None`` where nothing was recorded."""

    duration_seconds: float | None
    succeeded: int
    failed: int
    skipped: int
    rows_read: int | None
    rows_written: int | None
    rows_rejected: int | None
    tasks: tuple[dict[str, object], ...]
    tasks_more: int

    def tokens(self) -> dict[str, str]:
        """Return the figures as ``$$`` token values."""
        return {
            "duration": duration_text(self.duration_seconds),
            "tasks_succeeded": str(self.succeeded),
            "tasks_failed": str(self.failed),
            "tasks_skipped": str(self.skipped),
            "rows_read": _count(self.rows_read),
            "rows_written": _count(self.rows_written),
            "rows_rejected": _count(self.rows_rejected),
        }

    def document(self) -> dict[str, object]:
        """Return the figures for templates and payloads, with absent counts as ``None``."""
        return {
            "duration_seconds": self.duration_seconds,
            "duration": duration_text(self.duration_seconds),
            "tasks": {"succeeded": self.succeeded, "failed": self.failed, "skipped": self.skipped},
            "rows": {
                "read": self.rows_read,
                "written": self.rows_written,
                "rejected": self.rows_rejected,
            },
        }


def figures(
    statuses: Sequence[TaskStatus], start: datetime | None, end: datetime | None, now: datetime
) -> RunFigures:
    """Summarize the run's tasks; alert tasks themselves are left out."""
    work = [row for row in statuses if row.handler != Handler.ALERT]
    ordered = sorted(
        work,
        key=lambda row: (row.status != RunStatus.FAILED, not row.reject_count, row.task_code),
    )
    return RunFigures(
        elapsed_seconds(start, end or now) if start is not None else None,
        sum(row.status == RunStatus.SUCCESS for row in work),
        sum(row.status == RunStatus.FAILED for row in work),
        sum(row.status == RunStatus.SKIPPED for row in work),
        _total(row.source_count for row in work),
        _total(row.rows_written for row in work),
        _total(row.reject_count for row in work),
        tuple(_task(row, now) for row in ordered[:TASK_ROWS]),
        max(0, len(ordered) - TASK_ROWS),
    )


def _task(row: TaskStatus, now: datetime) -> dict[str, object]:
    seconds = (
        elapsed_seconds(row.start_date, row.end_date or now) if row.start_date is not None else None
    )
    return {
        "code": row.task_code,
        "status": row.status,
        "attempts": row.attempt_count,
        "duration_seconds": seconds,
        "duration": duration_text(seconds),
        "rows_read": row.source_count,
        "rows_written": row.rows_written,
        "rows_rejected": row.reject_count,
        "error": row.error_message,
    }


def _total(values: Iterable[int | None]) -> int | None:
    recorded = [int(value) for value in values if value is not None]
    return sum(recorded) if recorded else None


def _count(value: int | None) -> str:
    return "not recorded" if value is None else f"{value:,}"


def compose(params: Mapping[str, str], values: Mapping[str, str], handoff: Handoff) -> Message:
    """Fill the task's subject and body, or the built-in ones, from the event's values.

    The environment always leads the subject; the built-in body also carries the handoff.
    """
    default = CONDITION_BODY if values.get("trigger") == AlertTrigger.CONDITION else DEFAULT_BODY
    body = substitute(params.get("ALERT_BODY") or default, values, "ALERT_BODY")
    if not params.get("ALERT_BODY"):
        body = "\n".join([body, *handoff.lines()])
        if values.get("error_message"):
            body = f"{body}\n{values['error_message']}"
    subject = substitute(params.get("ALERT_SUBJECT") or DEFAULT_SUBJECT, values, "ALERT_SUBJECT")
    return Message(handoff.subject(subject), body)


def run_status(trigger: str, status: str) -> str:
    """Return the status an email shows; a run that was not clean reads COMPLETED_WITH_ERRORS."""
    return trigger if trigger == AlertTrigger.COMPLETED_WITH_ERRORS else status


def substitute(text: str, values: Mapping[str, str], setting: str) -> str:
    """Replace the ``$$`` tokens in ``text``; ``HandlerError`` naming an unknown one."""
    unknown = sorted({m.group(1) for m in TOKEN.finditer(text)} - set(values))
    if unknown:
        raise HandlerError(
            f"{setting} uses unknown token(s) {', '.join('$$' + t for t in unknown)}; the "
            f"tokens are {', '.join('$$' + t for t in TOKENS)}"
        )
    return TOKEN.sub(lambda m: values[m.group(1)], text)


def parameter_problems(params: Mapping[str, str], kind: AlertKind | None) -> list[str]:
    """Return what is wrong with an alert task's message settings for its channel's kind."""
    problems: list[str] = []
    blank = dict.fromkeys(TOKENS, "")
    for name in ("ALERT_SUBJECT", "ALERT_BODY"):
        if params.get(name):
            try:
                substitute(params[name], blank, name)
            except HandlerError as error:
                problems.append(str(error))
    if kind is not None and kind != AlertKind.EMAIL:
        for name in sorted(EMAIL_PARAMETERS & set(params)):
            problems.append(
                f"{name} applies to EMAIL channels only; this task's channel is {kind}; "
                f"remove {name} or select an EMAIL channel"
            )
    return problems
