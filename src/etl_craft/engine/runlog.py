"""Read run identities, task summaries, dependency state and SLA results.

Lifecycle writes belong to ``engine.transitions``. Tasks receive a selected pipeline run;
execution attempts keep separate immutable outcomes under each task summary.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Boolean, bindparam
from sqlalchemy.engine import Connection, Row

from etl_craft.core.cron import timezone
from etl_craft.core.enums import RunStatus, SlaStatus, YesNo
from etl_craft.core.errors import RunStateError
from etl_craft.core.full_refresh import FullRefresh
from etl_craft.core.graph import TaskRunState
from etl_craft.core.time import as_utc, busy_seconds
from etl_craft.engine.queries import statement


def fetch_active_pipeline_run_id(conn: Connection, pipeline_id: int) -> int | None:
    """Return the ``IN-PROGRESS`` run of ``pipeline_id``, or ``None``."""
    run_id = conn.execute(
        statement(conn, "active_pipeline_run"), {"pipeline_id": pipeline_id}
    ).scalar_one_or_none()
    return None if run_id is None else int(run_id)


def today(zone: str = "UTC") -> date:
    """Return today in the supplied project timezone; audit timestamps remain UTC."""
    return datetime.now(timezone(zone)).date()


def fetch_exclusive_run_id(conn: Connection, pipeline_id: int) -> int | None:
    """Return the run occupying a pipeline's exclusive admission slot."""
    row = conn.execute(
        statement(conn, "active_exclusive_run"), {"pipeline_id": pipeline_id}
    ).scalar_one_or_none()
    return None if row is None else int(row)


@dataclass(frozen=True)
class RunSelector:
    """An explicit run id or pipeline-scoped key, or the single non-terminal run."""

    run_id: int | None = None
    run_key: str | None = None

    def __post_init__(self) -> None:
        """Refuse conflicting or empty identities before looking at any run."""
        if self.run_id is not None and self.run_key is not None:
            raise RunStateError("choose `run_id` or `run_key`, not both")
        if self.run_id is not None and self.run_id < 1:
            raise RunStateError("`run_id` must be a positive integer")
        if self.run_key is not None and not self.run_key.strip():
            raise RunStateError("`run_key` must not be empty")


ACTIVE_RUN = RunSelector()


@dataclass(frozen=True)
class RunIdentity:
    """A run's identity and logical date, independent of when it started."""

    pipeline_run_id: int
    run_key: str
    trigger_kind: str
    run_date: date
    status: str
    task_selection: str | None = None
    run_label: str = ""


def run_candidates(conn: Connection, pipeline_id: int) -> list[RunIdentity]:
    """List runs of this pipeline by id, for selection and actionable refusals."""
    return [
        RunIdentity(
            int(r.pipeline_run_id),
            str(r.run_key),
            str(r.trigger_kind),
            as_date(r.run_date),
            str(r.status),
            r.task_selection,
            str(r.run_label),
        )
        for r in conn.execute(
            statement(conn, "pipeline_run_candidates"), {"pipeline_id": pipeline_id}
        )
    ]


def select_run(
    conn: Connection, pipeline_id: int, selector: RunSelector = ACTIVE_RUN
) -> RunIdentity:
    """Select exactly one run; never select an ended run without an explicit identity."""
    candidates = run_candidates(conn, pipeline_id)
    matches = [
        r
        for r in candidates
        if (
            r.pipeline_run_id == selector.run_id
            if selector.run_id is not None
            else r.run_key == selector.run_key
            if selector.run_key is not None
            else r.task_selection is None and r.status in {RunStatus.QUEUED, RunStatus.IN_PROGRESS}
        )
    ]
    if len(matches) == 1:
        return matches[0]
    listed = (
        "\n".join(
            f"{r.run_label}: {r.status}; select with --run-id {r.pipeline_run_id}"
            for r in candidates[:20]
        )
        or "(no runs)"
    )
    raise RunStateError(
        f"run selection (`run_id`={selector.run_id!r}, `run_key`={selector.run_key!r}) "
        f"matched {len(matches)} runs; expected one explicit `run_id` or "
        "`run_key`, or the single non-terminal whole-pipeline run. "
        "Ended runs require explicit selection. Candidates (newest first):\n" + listed
    )


@dataclass(frozen=True)
class RunKind:
    """The date a run runs as of, and whether it is a backfill or a one-time full refresh."""

    run_date: date
    backfill: bool
    full_refresh: bool = False


def fetch_run_kind(conn: Connection, pipeline_run_id: int) -> RunKind:
    """Return the run date and backfill flag of ``pipeline_run_id``, which must exist."""
    row = conn.execute(
        statement(conn, "pipeline_run_kind"), {"pipeline_run_id": pipeline_run_id}
    ).one()
    return RunKind(as_date(row.run_date), row.backfill == YesNo.YES, row.full_refresh == YesNo.YES)


def as_date(value: object) -> date:
    """Read a ``DATE`` column: a ``date`` from PostgreSQL, ``YYYY-MM-DD`` text from SQLite."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


@dataclass(frozen=True)
class TaskRunBinding:
    """A task's row under a run: its id, its status, and whether this call created it."""

    task_run_id: int
    status: str
    created: bool = False


@dataclass(frozen=True)
class TaskRunResult:
    """A task run's status, error message and attempt count, read back after it ran."""

    status: str
    error_message: str | None
    attempt_count: int


def fetch_task_run_result(conn: Connection, task_run_id: int) -> TaskRunResult:
    """Return the current status of ``task_run_id``; a crashed task is still ``IN-PROGRESS``."""
    row = conn.execute(statement(conn, "task_run_result"), {"task_run_id": task_run_id}).one()
    return TaskRunResult(row.status, row.error_message, row.attempt_count)


def fetch_task_run_status(conn: Connection, task_id: int, pipeline_run_id: int) -> str | None:
    """Return the status of ``task_id`` under ``pipeline_run_id``, or ``None`` if it has no row."""
    row = conn.execute(
        statement(conn, "task_run"), {"task_id": task_id, "pipeline_run_id": pipeline_run_id}
    ).one_or_none()
    return None if row is None else str(row.status)


def fetch_pipeline_run_status(conn: Connection, pipeline_run_id: int) -> str:
    """Return the status of ``pipeline_run_id``, which must exist."""
    return str(
        conn.execute(
            statement(conn, "pipeline_run_status"), {"pipeline_run_id": pipeline_run_id}
        ).scalar_one()
    )


def fetch_run_state(
    conn: Connection, pipeline_run_id: int, task_ids: Sequence[int]
) -> dict[int, TaskRunState]:
    """Return the state of each of ``task_ids`` under the run, as the dependency graph reads it.

    A task with no row is left out: it has not run. So is a task an operator asked to run
    again (``fetch_rerun_requests``): until it is admitted, it reads as not run.
    """
    states = {}
    for row in _run_state_rows(conn, pipeline_run_id, task_ids):
        if row.rerun_pending:
            continue
        plan = row.full_refresh_plan and FullRefresh.deserialize(row.full_refresh_plan)
        states[row.task_id] = task_run_state(
            row, full_refresh=bool(plan and plan.covers(row.task_code))
        )
    return states


def fetch_rerun_requests(
    conn: Connection, pipeline_run_id: int, task_ids: Sequence[int]
) -> set[int]:
    """Return the tasks of the run an operator asked to run again and that have not run since."""
    return {
        int(row.task_id)
        for row in _run_state_rows(conn, pipeline_run_id, task_ids)
        if row.rerun_pending
    }


def _run_state_rows(
    conn: Connection, pipeline_run_id: int, task_ids: Sequence[int]
) -> list[Row[Any]]:
    if not task_ids:
        return []
    query = (
        statement(conn, "run_state")
        .bindparams(bindparam("task_ids", expanding=True))
        .columns(rerun_pending=Boolean)
    )
    return list(
        conn.execute(query, {"pipeline_run_id": pipeline_run_id, "task_ids": list(task_ids)})
    )


def task_run_state(row: Row[Any], *, full_refresh: bool = False) -> TaskRunState:
    """Read a ``run_state``-shaped row: status, counts, attempts, times and failure class.

    ``full_refresh`` marks a task a full refresh re-reads: its ``HAS_DATA`` reads as ``SUCCESS``.
    """
    return TaskRunState(
        full_refresh=full_refresh,
        status=row.status,
        rows_written=row.rows_written,
        source_count=row.source_count,
        insert_count=row.insert_count,
        update_count=row.update_count,
        delete_count=row.delete_count,
        reject_count=row.reject_count,
        duplicate_count=row.duplicate_count,
        attempt_count=row.attempt_count,
        started=None if row.start_date is None else as_utc(row.start_date),
        ended=None if row.end_date is None else as_utc(row.end_date),
        error_class=row.error_class,
        attempt_status=row.attempt_status,
    )


def fetch_task_run_facts(conn: Connection, task_run_id: int) -> TaskRunState:
    """Return what a run condition can read about one finished task run."""
    return task_run_state(
        conn.execute(statement(conn, "task_run_facts"), {"task_run_id": task_run_id}).one()
    )


@dataclass(frozen=True)
class SlaResult:
    """How a finished run measured against its pipeline's ``SLA_IN_HOURS``."""

    status: SlaStatus
    sla_hours: float
    elapsed_hours: float

    def describe(self) -> str:
        """Return one line for an outcome message or an alert."""
        return f"SLA of {self.sla_hours:g} h {self.status} (ran {self.elapsed_hours:.2f} h)"


def elapsed_hours(start: datetime, now: datetime) -> float:
    """Return the hours from ``start`` to ``now``, reading a naive ``start`` as UTC."""
    return (as_utc(now) - as_utc(start)).total_seconds() / 3600


@dataclass(frozen=True)
class RunEnding:
    """Whether ``finalize_pipeline_run`` ended the run, and its SLA as recorded."""

    ended: bool
    sla: SlaResult | None


@dataclass(frozen=True)
class RunSla:
    """When a run started, and the SLA status recorded for it so far."""

    start_date: datetime
    sla_status: str | None


def fetch_run_sla(conn: Connection, pipeline_run_id: int) -> RunSla:
    """Return when ``pipeline_run_id`` started and its SLA status so far."""
    row = conn.execute(
        statement(conn, "pipeline_run_sla"), {"pipeline_run_id": pipeline_run_id}
    ).one()
    return RunSla(row.start_date, row.sla_status)


def active_seconds_by_run(
    conn: Connection,
    ends: Mapping[int, datetime | None],
    now: datetime | None = None,
) -> dict[int, float]:
    """Return active attempt seconds per run, merging overlapping attempt spans."""
    if not ends:
        return {}
    cutoff = datetime.now(UTC) if now is None else as_utc(now)
    query = statement(conn, "run_times").bindparams(bindparam("run_ids", expanding=True))
    spans: dict[int, list[tuple[datetime, datetime]]] = {run_id: [] for run_id in ends}
    for row in conn.execute(query, {"run_ids": sorted(ends)}):
        if row.wait_kind is not None or row.began_at is None:
            continue
        began = as_utc(row.began_at)
        run_end = ends[row.pipeline_run_id]
        raw_end = (
            as_utc(row.ended_at)
            if row.ended_at is not None
            else (as_utc(run_end) if run_end is not None else cutoff)
        )
        spans[row.pipeline_run_id].append((began, max(began, raw_end)))
    return {run_id: busy_seconds(intervals) for run_id, intervals in spans.items()}
