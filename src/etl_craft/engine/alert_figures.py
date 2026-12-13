"""Statistics and a bounded task table for one alert's run."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime

from etl_craft.core.enums import Handler, RunStatus
from etl_craft.core.time import duration_text, elapsed_seconds
from etl_craft.engine.repository.runs import TaskStatus

TASK_ROWS = 50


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
