"""Number materialized rows in their writer's EC_ROW_ID range, and count what the writer wrote."""

from dataclasses import replace

from etl_craft.core.enums import SqlAction
from etl_craft.dialects.warehouse.row_ids import (
    WRITER_SPAN,
    row_number,
    writer_floor,
    written_rows_sql,
)
from etl_craft.handlers.registry import HandlerResult
from etl_craft.handlers.sql.session import Session
from etl_craft.handlers.sql.spec import SqlTask


def task_run_counts(session: Session, task: SqlTask, result: HandlerResult) -> HandlerResult:
    """Count every row the task run wrote, whichever of its tries wrote it.

    A try can commit its merge or soft delete and be lost before it reports. The next one then
    finds nothing left to change, and its own counts would say that the task wrote nothing.
    Appends and replacements write their whole batch again, and a hard delete leaves no row to
    count, so those keep this try's counts.
    """
    params = {"task_run_id": session.task_run_id}
    step = "count the rows this task run wrote"
    if task.action == SqlAction.DELETE_ROWS and not task.hard_delete:
        sql = f"SELECT COUNT(*) FROM {session.relation} WHERE EC_TASK_RUN_ID = :task_run_id"
        deleted = int(session.run(sql, params, step=step).scalar_one())
        return replace(result, delete_count=deleted, rows_written=deleted)
    if task.action not in (SqlAction.SCD1_MERGE, SqlAction.SCD2_MERGE):
        return result
    floor = writer_floor(session.target, session.task_run_id)
    wrote = session.run(
        written_rows_sql(session.relation),
        {**params, "floor": floor, "ceiling": floor + WRITER_SPAN},
        step=step,
    ).one()
    inserted = int(wrote.inserted)
    if task.action == SqlAction.SCD1_MERGE:
        updated, written = int(wrote.written) - inserted, int(wrote.written)
    else:
        updated, written = int(wrote.closed), inserted + int(wrote.closed)
        inserted -= updated
    return replace(result, insert_count=inserted, update_count=updated, rows_written=written)


def staged_base(session: Session, stage: str, predicate: str = "") -> int:
    """Count the rows that get an ID and return the ID before them."""
    count = session.count(f"SELECT COUNT(*) FROM {stage} {predicate}", step="staged new ROW_IDs")
    return session.row_id_base(count)


def numbered_merge_source(session: Session, stage: str, key_match: str) -> str:
    """Freeze which SCD1 keys are inserts before numbering them."""
    from etl_craft.dialects.warehouse.merges import internal_column

    fresh = internal_column(tuple(name for name, _ in session.columns(stage)), "__etl_insert_key")
    chosen = session.create_scratch(
        session.scratch("scd1_ids"),
        f"SELECT s.*, NOT EXISTS (SELECT 1 FROM {session.target} t WHERE {key_match}) "
        f"AS {fresh} FROM {stage} s",
        step="stage new and existing merge keys",
    )
    base = staged_base(session, chosen, f"WHERE {fresh}")
    return (
        f"(SELECT s.*, CASE WHEN {fresh} THEN {row_number(base, f'PARTITION BY {fresh} ')} "
        f"END AS EC_ROW_ID FROM {chosen} s)"
    )
