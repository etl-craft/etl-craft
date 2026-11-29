"""What an alert says: one subject and body for every channel kind, and the email around them.

``ALERT_SUBJECT`` and ``ALERT_BODY`` may use ``$$trigger`` (the event: ``FAILURE``,
``SUCCESS``, ``COMPLETED_WITH_ERRORS``, ``SLA_BREACH``, ``LOST`` or ``GATE_WAIT_OVER_<n>``),
``$$status`` (the source run's status), ``$$pipeline_id``, ``$$pipeline_run_id`` (the source
run), ``$$task_run_id`` (this alert task's run), ``$$pipeline_code``, ``$$task_code`` and
``$$error_message``, and the source run's figures: ``$$duration``, ``$$tasks_succeeded``,
``$$tasks_failed``, ``$$tasks_skipped``, ``$$rows_read``, ``$$rows_written`` and
``$$rows_rejected``. A count no task recorded reads ``not recorded``, never ``0``. Any other
``$$`` token is refused. Email channels also read ``EMAIL_TEMPLATE``, ``EMAIL_TEMPLATE_TEXT``
and ``EMAIL_PIPELINES``.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from etl_craft.core.alerts import AlertKind, AlertTrigger
from etl_craft.core.enums import Handler, RunStatus
from etl_craft.core.errors import HandlerError
from etl_craft.core.text import TOKEN
from etl_craft.core.time import duration_text, elapsed_seconds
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
TASK_ROWS = 50
"""The most tasks an alert lists; the rest are counted."""


@dataclass(frozen=True)
class Message:
    """The words every channel kind sends."""

    subject: str
    body: str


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


def compose(params: Mapping[str, str], values: Mapping[str, str]) -> Message:
    """Fill the task's subject and body, or the built-in ones, from the event's values."""
    body = substitute(params.get("ALERT_BODY") or DEFAULT_BODY, values, "ALERT_BODY")
    if not params.get("ALERT_BODY") and values.get("error_message"):
        body = f"{body}\n{values['error_message']}"
    subject = substitute(params.get("ALERT_SUBJECT") or DEFAULT_SUBJECT, values, "ALERT_SUBJECT")
    return Message(safe_subject(subject), body)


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
