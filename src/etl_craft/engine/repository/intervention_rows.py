"""What operators changed in runs, in ``AUD_RUN_INTERVENTIONS``, and the changes themselves."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import Boolean, bindparam
from sqlalchemy.engine import Connection

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as, current_actor
from etl_craft.core.enums import InterventionAction
from etl_craft.engine.queries import statement


@dataclass(frozen=True)
class Intervention:
    """One change to a run: what, from what to what, who, when and why.

    ``task_code`` is ``None`` for a change to the run itself; ``to_status`` is ``None`` for a
    task reset to run again.
    """

    intervention_id: int
    pipeline_run_id: int
    task_code: str | None
    action: str
    from_status: str | None
    to_status: str | None
    rows_written: int | None
    previous_message: str | None
    reason: str
    requested_by: str
    requested_at: datetime
    item_key: str | None = None

    run_label: str = ""


@dataclass(frozen=True)
class TaskRow:
    """A task's row under a run, whether an operator marked it, and who consumed it, if anyone."""

    task_run_id: int
    task_id: int
    task_code: str
    status: str
    error_message: str | None
    marked: bool
    has_rule_runs: bool
    consumed_by: str | None = None
    has_attempts: bool = False


@dataclass(frozen=True)
class InterventionDetails:
    """Optional prior evidence and item scope of an operator's decision."""

    previous_message: str | None = None
    item_key: str | None = None


NO_DETAILS = InterventionDetails()


def record_intervention(
    conn: Connection,
    *,
    pipeline_id: int,
    pipeline_run_id: int,
    action: InterventionAction,
    reason: str,
    requested_by: str,
    task_id: int | None = None,
    from_status: str | None = None,
    to_status: str | None = None,
    rows_written: int | None = None,
    details: InterventionDetails = NO_DETAILS,
) -> None:
    """Record one change an operator made to a run, or to a task under it."""
    conn.execute(
        statement(conn, "insert_intervention"),
        {
            "item_key": details.item_key,
            "pipeline_id": pipeline_id,
            "pipeline_run_id": pipeline_run_id,
            "task_id": task_id,
            "action": str(action),
            "from_status": from_status,
            "to_status": to_status,
            "rows_written": rows_written,
            "previous_message": details.previous_message,
            "reason": reason,
            "requested_by": requested_by,
            "requested_by_kind": current_actor().kind.value,
            "now": datetime.now(UTC),
        },
    )


def resolve_rerun(conn: Connection, *, pipeline_run_id: int, task_id: int, why: str) -> str:
    """Record that a requested rerun does not run: the task keeps its row, and ``why`` says why.

    Return the status the task keeps.
    """
    from etl_craft.engine.runlog import fetch_task_run_status

    status = fetch_task_run_status(conn, task_id, pipeline_run_id)
    pipeline_id = (
        conn.execute(statement(conn, "transition_row_run"), {"row_id": pipeline_run_id})
        .one()
        .pipeline_id
    )
    with acting_as(SYSTEM_ACTOR):
        record_intervention(
            conn,
            pipeline_id=pipeline_id,
            pipeline_run_id=pipeline_run_id,
            action=InterventionAction.RERUN,
            reason=f"not run again: {why}",
            requested_by=SYSTEM_ACTOR.name,
            task_id=task_id,
            from_status=status,
            to_status=status,
        )
    return str(status)


def fetch_task_rows(conn: Connection, pipeline_run_id: int) -> list[TaskRow]:
    """Return every task row under ``pipeline_run_id``, by task code."""
    return [
        TaskRow(**row._mapping)
        for row in conn.execute(
            statement(conn, "run_task_rows").columns(
                marked=Boolean, has_rule_runs=Boolean, has_attempts=Boolean
            ),
            {"pipeline_run_id": pipeline_run_id},
        )
    ]


def fetch_interventions(conn: Connection, run_ids: set[int]) -> list[Intervention]:
    """Return changes to the listed runs, oldest first."""
    if not run_ids:
        return []
    query = statement(conn, "run_interventions").bindparams(bindparam("run_ids", expanding=True))
    return [
        Intervention(**row._mapping) for row in conn.execute(query, {"run_ids": sorted(run_ids)})
    ]
