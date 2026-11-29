"""A pipeline run's tasks and their outcomes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.engine import Connection

from etl_craft.core.time import as_utc
from etl_craft.engine.queries import statement

PENDING = "PENDING"
"""The status reported for a task with no row under the run: it never started."""


@dataclass(frozen=True)
class TaskStatus:
    """One active task's outcome under a pipeline run."""

    task_id: int
    task_code: str
    handler: str
    status: str
    error_message: str | None
    attempt_count: int
    standing_pause_id: int | None = None
    start_date: datetime | None = None
    end_date: datetime | None = None
    source_count: int | None = None
    rows_written: int | None = None
    reject_count: int | None = None

    def __post_init__(self) -> None:
        """Normalize SQLite and PostgreSQL timestamps to aware UTC values."""
        for name in ("start_date", "end_date"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, as_utc(value))


def fetch_task_statuses_for_run(
    conn: Connection, pipeline_id: int, pipeline_run_id: int
) -> list[TaskStatus]:
    """Return every active task in ``pipeline_id`` with its status under ``pipeline_run_id``."""
    rows = conn.execute(
        statement(conn, "task_statuses_for_run"),
        {"pipeline_id": pipeline_id, "pipeline_run_id": pipeline_run_id},
    )
    return [TaskStatus(**row._mapping) for row in rows]


@dataclass(frozen=True)
class LatestPipelineRun:
    """A pipeline's most recently started run."""

    pipeline_run_id: int
    status: str
    start_date: datetime | None
    end_date: datetime | None


def fetch_latest_pipeline_run(conn: Connection, pipeline_id: int) -> LatestPipelineRun | None:
    """Return the most recently started run of ``pipeline_id``, or ``None`` if it never ran."""
    row = conn.execute(
        statement(conn, "latest_pipeline_run"), {"pipeline_id": pipeline_id}
    ).one_or_none()
    if row is None:
        return None
    return LatestPipelineRun(**row._mapping)
