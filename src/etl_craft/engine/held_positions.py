"""Source positions a ``COMMIT_POSITIONS=RUN`` pipeline holds until its run ends successfully.

A task of such a pipeline records its offset, consumed event keys and matched event files in
``AUD_HELD_POSITIONS`` instead of the committed tables. The transaction that ends the run
``SUCCESS`` or ``SKIPPED`` copies them into the committed tables; a ``FAILED`` or ``CANCELLED``
ending commits none, so the next run reads the same range again.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime

from sqlalchemy.engine import Connection

from etl_craft.core.actor import current_actor
from etl_craft.core.enums import RunStatus, SqlAction
from etl_craft.core.enums_positions import CommitPositions, HeldPositionKind
from etl_craft.core.errors import RunRefusedError
from etl_craft.core.faults import fault_point
from etl_craft.engine.queries import statement
from etl_craft.engine.transition_guards import actor_parameters


def position_findings(
    commit_positions: str | None,
    params: Mapping[str, str],
    before: Iterable[Mapping[str, str]] = (),
) -> list[tuple[bool, str]]:
    """``validate`` findings for a task's pipeline commit mode, each marked failing or warning.

    ``before`` holds the parameters of the tasks of the same pipeline that always succeed
    before this one. An append whose target one of them first clears with ``DELETE_ROWS`` is
    a delete-and-load: a failed run's rows are deleted again before the next run appends.
    """
    if commit_positions not in {None, *CommitPositions}:
        return [
            (
                True,
                f"CFG_PIPELINES.COMMIT_POSITIONS is {commit_positions!r}; expected TASK or RUN; "
                "set COMMIT_POSITIONS in pipelines.csv and deploy",
            )
        ]
    if commit_positions != CommitPositions.RUN:
        return []
    if _action(params) != SqlAction.APPEND_TABLE or any(
        _action(task) == SqlAction.DELETE_ROWS and _target(task) == _target(params)
        for task in before
    ):
        return []
    return [
        (
            False,
            "SQL_ACTION APPEND_TABLE in a COMMIT_POSITIONS=RUN pipeline: when the run fails, the "
            "next run reads the same source range and appends its rows again; use a merge "
            "action, delete the rows first with a DELETE_ROWS task on the same target that "
            "this task depends on with .SUCCESS, or set COMMIT_POSITIONS=TASK",
        )
    ]


def _action(params: Mapping[str, str]) -> str:
    return (params.get("SQL_ACTION") or "").strip().upper()


def _target(params: Mapping[str, str]) -> str:
    return (params.get("TARGET_OBJECT") or "").strip().lower()


def holds_positions(conn: Connection, task_run_id: int) -> bool:
    """Whether the task run's pipeline commits its positions with the run."""
    query = statement(conn, "held_positions_mode")
    return bool(conn.execute(query, {"task_run_id": task_run_id}).scalar_one())


def hold(
    conn: Connection,
    task_run_id: int,
    kind: HeldPositionKind,
    value: str | None,
    offset_type: str | None = None,
) -> bool:
    """Hold one position for the task run's run; ``False`` when its pipeline commits per task."""
    held = conn.execute(
        statement(conn, "held_positions_hold"),
        {
            "task_run_id": task_run_id,
            "kind": kind.value,
            "offset_type": offset_type,
            "value": value,
            **actor_parameters(current_actor()),
        },
    )
    return held.rowcount == 1


def check_recovery(conn: Connection, run_id: int) -> None:
    """Refuse to resume a run whose window or held range another run has already committed."""
    from etl_craft.engine.timestamp_windows import check_window_recovery

    check_window_recovery(conn, run_id)
    conflict = conn.execute(
        statement(conn, "held_positions_conflict"), {"run_id": run_id}
    ).one_or_none()
    if conflict is not None:
        raise _refusal(run_id, conflict.task_id, conflict.later_run_id, conflict.ended_at)


def _refusal(run_id: int, task_id: int, later: int, ended_at: datetime) -> RunRefusedError:
    return RunRefusedError(
        f"run {run_id}, task_id={task_id}: run {later} re-read this run's held source "
        f"positions and committed them at {ended_at}; found a later commit, expected none; "
        f"leave this run ended, because its rows reached the target through run {later}"
    )


def end_positions(conn: Connection, run_id: int, status: str) -> None:
    """Release a failed run's windows, or commit a successful run's held positions."""
    if status in {RunStatus.FAILED, RunStatus.CANCELLED}:
        from etl_craft.engine.timestamp_windows import release_run_windows

        release_run_windows(conn, run_id, status)
    if status not in {RunStatus.SUCCESS, RunStatus.SKIPPED}:
        return
    held = conn.execute(statement(conn, "held_positions_of_run"), {"run_id": run_id}).all()
    if not held:
        return
    conflict = conn.execute(
        statement(conn, "held_positions_conflict"), {"run_id": run_id}
    ).one_or_none()
    if conflict is not None:
        raise _refusal(run_id, conflict.task_id, conflict.later_run_id, conflict.ended_at)
    from etl_craft.engine.repository.offsets import StoredOffset, save_task_offset

    for row in held:
        if row.kind == HeldPositionKind.OFFSET:
            save_task_offset(conn, row.task_id, StoredOffset(row.offset_type, row.value))
            continue
        params = {"task_id": row.task_id, "task_run_id": row.task_run_id}
        if row.kind == HeldPositionKind.EVENT_FILE:
            query, params["file_path"] = "held_event_file_commit", row.value
        else:
            query, params["event_key"] = "consume_event_key", row.value
            params["actor"] = current_actor().name
        committed = conn.execute(statement(conn, query), params)
        if committed.rowcount != 1:
            raise RunRefusedError(
                f"run {run_id}, task_id={row.task_id}: held {row.kind.lower()} {row.value!r} "
                "was already consumed by another run; expected it unconsumed; finish or cancel "
                "the run that consumed it, then rerun this pipeline"
            )
    fault_point("pipeline.after_positions")
