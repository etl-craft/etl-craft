"""The writing SQL actions on a generic warehouse, in standard SQL only.

Every action first loads the SELECT into work tables, whose columns have the types
``columns.csv`` declares, so a value the target cannot hold fails before the target is touched.
The target is then written in one transaction with no DDL in it, because many databases commit
at every CREATE and DROP. Work tables are recorded in the Engine DB before they are created, so
the next try drops what a killed one left.

Merges compare the columns themselves instead of a stored hash; ``HASH_KEY`` stays NULL.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import replace

from etl_craft.core.enums import SqlAction
from etl_craft.core.errors import SqlGuardError
from etl_craft.core.faults import fault_point
from etl_craft.core.text import as_subquery
from etl_craft.dialects.warehouse.standard_rules import rule_problems
from etl_craft.handlers.registry import HandlerResult
from etl_craft.handlers.sql.actions import create_view, drop_table, empties_target
from etl_craft.handlers.sql.context import ActionContext
from etl_craft.handlers.sql.creation import setup_table
from etl_craft.handlers.sql.deletes import check_soft
from etl_craft.handlers.sql.session import Session
from etl_craft.handlers.sql.standard_stage import (
    Staged,
    create_stage,
    create_work_table,
    declared_stage,
    drop_work_tables,
    fill_stage,
    select_columns,
)
from etl_craft.handlers.sql.tables import (
    AUDIT_COLUMNS,
    duplicate_keys_error,
    refuse_empty,
    refuse_null_keys,
    require_target,
    tied_order_error,
)
from etl_craft.warehouse.connection import warehouse_relation
from etl_craft.warehouse.screening import plain_utc

EXAMPLES = 5
"""Rows quoted in a refusal."""


def run_standard(session: Session, action: ActionContext) -> HandlerResult:
    """Run one action and commit it, or undo it; then drop the work tables."""
    _refuse_unsupported(session, action)
    try:
        result = _ACTIONS[action.task.action](session, action)
        fault_point("sql.standard.before_commit")
        session.conn.commit()
    except BaseException:
        # Dropping a work table would commit a half-written target on many databases.
        session.conn.rollback()
        raise
    finally:
        drop_work_tables(session)
    return result


def _refuse_unsupported(session: Session, action: ActionContext) -> None:
    label = f"{action.context.pipeline_code}.{action.context.task_code}"
    warehouse_relation(action.context.config, session.target)
    if action.uploads:
        raise SqlGuardError(
            f"{label}: {session.target}: a generic warehouse does not take uploaded files; "
            "load them on a supported warehouse"
        )
    if problems := rule_problems(action.task.load_rules):
        raise SqlGuardError(f"{label}: " + "; ".join(problems))
    problem = session.dialect.unsuitable(session.conn.engine, session.schema)
    if problem is not None:
        raise SqlGuardError(f"{session.action} {session.target}: {problem}")


def _numbered(base: int) -> str:
    return f"{base} + ROW_NUMBER() OVER ()"


def _stamp(action: ActionContext) -> dict[str, object]:
    """Return the audit values, with the write time as plain UTC: drivers disagree on offsets."""
    return {**action.stamp, "now": plain_utc(action.now)}


# Replacing and appending


def _create_table(session: Session, action: ActionContext) -> HandlerResult:
    """Build the whole table under a work name, then drop the old one and create the new.

    Where the database commits at every DROP and CREATE, a crash in between leaves no table and
    the next try creates it. Tables to keep use SETUP_TABLE with a writing action instead.
    """
    select_columns(session, action)
    if session.target_relation_type() == "VIEW":
        raise SqlGuardError(
            f"CREATE_TABLE {session.target}: a view of that name exists; choose another "
            "TARGET_OBJECT or drop the view"
        )
    context = action.context
    base = session.row_id_base(0, existing=False)
    built = create_work_table(
        session,
        "build",
        f"CREATE TABLE {{table}} AS SELECT etl_src.*, {int(context.pipeline_run_id)} AS "
        f"PIPELINE_RUN_ID, {int(context.pipeline_id)} AS PIPELINE_ID, "
        f"{int(context.task_run_id)} AS TASK_RUN_ID, {_numbered(base)} AS ROW_ID "
        f"FROM {as_subquery(action.select_sql)} etl_src",
    )
    session.conn.commit()
    source = session.count(f"SELECT COUNT(*) FROM {built}", step="source rows")
    if not action.task.allow_empty:
        refuse_empty(session, source, context.task_code)
    if session.target_relation_type() is not None:
        session.run(f"DROP TABLE {session.relation}", step="drop the old target")
    fault_point("sql.replace.after_clear")
    session.run(
        f"CREATE TABLE {session.relation} AS SELECT * FROM {built}",
        step="create the target from the SELECT",
    )
    session.clear_hash_version = True
    return HandlerResult(source_count=source, insert_count=source)


def _overwrite_table(session: Session, action: ActionContext) -> HandlerResult:
    """Delete every row and insert the SELECT's, in one transaction."""
    staged = declared_stage(session, action)
    if not action.task.allow_empty:
        refuse_empty(session, staged.source, action.context.task_code)
    base = session.row_id_base(staged.rows)
    session.run(f"DELETE FROM {session.relation}", step="empty the target")
    fault_point("sql.replace.after_clear")
    _insert(session, action, staged.table, staged.names, base)
    return staged.result(insert_count=staged.rows)


def _append_table(session: Session, action: ActionContext) -> HandlerResult:
    """Replace this task run's own rows, so a retry never repeats them."""
    staged = declared_stage(session, action)
    base = session.row_id_base(staged.rows)
    if empties_target(session, action):
        session.run(f"DELETE FROM {session.relation}", step="empty the target for a full refresh")
    else:
        session.run(
            f"DELETE FROM {session.relation} WHERE TASK_RUN_ID = :task_run_id",
            {"task_run_id": action.context.task_run_id},
            step="clear this task run's previous append",
        )
    fault_point("sql.append.after_delete")
    _insert(session, action, staged.table, staged.names, base)
    fault_point("sql.append.after_insert")
    return staged.result(insert_count=staged.rows)


_INSERTED = {
    "PIPELINE_RUN_ID": ":pipeline_run_id",
    "PIPELINE_ID": ":pipeline_id",
    "TASK_RUN_ID": ":task_run_id",
    "CREATE_DATE": ":now",
    "CREATED_BY": ":updated_by",
    "UPDATE_DATE": ":now",
    "UPDATED_BY": ":updated_by",
    "DELETE_FLAG": "'N'",
    "ACTIVE_FLAG": "'Y'",
}


def _insert(
    session: Session,
    action: ActionContext,
    stage: str,
    names: list[str],
    base: int,
    where: str = "",
) -> None:
    """Insert the stage's rows with the audit columns this action writes, numbered."""
    written = {"PIPELINE_RUN_ID", *AUDIT_COLUMNS[action.task.action]}
    audit = {name: value for name, value in _INSERTED.items() if name in written}
    columns = ", ".join((*names, *audit, "ROW_ID"))
    values = ", ".join((*(f"s.{name}" for name in names), *audit.values(), _numbered(base)))
    session.run(
        f"INSERT INTO {session.relation} ({columns}) SELECT {values} FROM {stage} s{where}",
        _stamp(action),
        step="insert the rows",
    )


# Merges


def _keyed_stage(
    session: Session, action: ActionContext, stage: str, types: Sequence[tuple[str, str]]
) -> tuple[str, int]:
    """Copy one row per merge key into a keyed work table; return it and the rows left out.

    Its primary key lets the database look each row up, and proves the keys are unique.
    """
    task = action.task
    keys = ", ".join(task.merge_key)
    refuse_null_keys(session, stage, task.merge_key)
    repeated = f"SELECT {keys}, COUNT(*) AS n FROM {stage} GROUP BY {keys} HAVING COUNT(*) > 1"
    found = session.run(
        f"SELECT COUNT(*) AS key_count, COALESCE(SUM(n - 1), 0) AS extra FROM ({repeated}) d",
        step="duplicate merge keys",
    ).one()
    names = ", ".join(name for name, _ in types)
    source = f"SELECT {names} FROM {stage}"
    if found.key_count:
        if task.dedupe_order is None:
            sample = session.run(
                f"{repeated} ORDER BY {keys}", step="examples of duplicate merge keys"
            ).fetchmany(EXAMPLES)
            raise duplicate_keys_error(task.merge_key, int(found.key_count), sample)
        _refuse_ties(session, stage, task.merge_key, task.dedupe_order, [n for n, _ in types])
        source = (
            f"SELECT {names} FROM (SELECT {names}, ROW_NUMBER() OVER (PARTITION BY {keys} "
            f"ORDER BY {task.dedupe_order}) AS etl_rn FROM {stage}) ranked WHERE etl_rn = 1"
        )
    columns = ", ".join(f"{name} {kind}" for name, kind in types)
    keyed = create_work_table(
        session, "keyed", f"CREATE TABLE {{table}} ({columns}, PRIMARY KEY ({keys}))"
    )
    session.conn.commit()
    session.run(f"INSERT INTO {keyed} ({names}) {source}", step="keep one row per merge key")
    session.conn.commit()
    return keyed, int(found.extra)


def _refuse_ties(
    session: Session, stage: str, merge_key: tuple[str, ...], order: str, names: list[str]
) -> None:
    keys = ", ".join(merge_key)
    held = {key.lower() for key in merge_key}
    differs = " OR ".join(
        f"COUNT(DISTINCT {name}) > 1 OR (COUNT({name}) > 0 AND COUNT({name}) < COUNT(*))"
        for name in names
        if name.lower() not in held
    )
    if not differs:
        return
    listed = ", ".join(names)
    tied = (
        f"SELECT {keys} FROM (SELECT {listed}, RANK() OVER (PARTITION BY {keys} "
        f"ORDER BY {order}) AS etl_r FROM {stage}) ranked WHERE etl_r = 1 "
        f"GROUP BY {keys} HAVING {differs}"
    )
    ties = session.count(f"SELECT COUNT(*) FROM ({tied}) t", step="ties in MERGE_DEDUPE_ORDER")
    if ties:
        sample = session.run(f"{tied} ORDER BY {keys}", step="examples of ties").fetchmany(EXAMPLES)
        raise tied_order_error(merge_key, order, ties, sample)


def _match(keys: tuple[str, ...], target: str) -> str:
    return " AND ".join(f"s.{key} = {target}.{key}" for key in keys)


def _changed(columns: Sequence[str], target: str, *, preserve: bool = False) -> str:
    """Compare columns so that NULL equals NULL; ``preserve`` ignores a NULL in the SELECT."""
    parts = []
    for column in columns:
        old, new = f"{target}.{column}", f"s.{column}"
        parts.append(f"{old} <> {new}")
        parts.append(f"({old} IS NULL AND {new} IS NOT NULL)")
        if not preserve:
            parts.append(f"({old} IS NOT NULL AND {new} IS NULL)")
    return " OR ".join((*parts, f"{target}.DELETE_FLAG = 'Y'"))


def _merge_stage(session: Session, action: ActionContext) -> tuple[Staged, int | None]:
    """Return the stage with one row per key, and the duplicates left out by an order."""
    task = action.task
    staged = declared_stage(session, action)
    returned = {name.lower() for name in staged.names}
    missing = [name for name in task.merge_compare_columns if name.lower() not in returned]
    if missing:
        raise SqlGuardError(
            f"{session.action} {session.target}: MERGE_COMPARE_COLUMNS names "
            f"{', '.join(missing)}, which the SELECT does not return; return them or correct "
            "MERGE_COMPARE_COLUMNS"
        )
    assert action.state is not None
    types = [(name, kind) for name, kind, _ in action.state.declared]
    keyed, duplicates = _keyed_stage(session, action, staged.table, types)
    return replace(staged, table=keyed), duplicates if task.dedupe_order else None


def _scd1_merge(session: Session, action: ActionContext) -> HandlerResult:
    """Update changed rows in place, then insert the keys the target does not have."""
    task = action.task
    staged, duplicates = _merge_stage(session, action)
    stage, names = staged.table, staged.names
    target = session.table
    match = _match(task.merge_key, target)
    changed = _changed(task.merge_compare_columns, target, preserve=task.preserve_target)
    keys = {key.lower() for key in task.merge_key}

    def new_value(column: str) -> str:
        value = f"(SELECT s.{column} FROM {stage} s WHERE {match})"
        return f"COALESCE({value}, {target}.{column})" if task.preserve_target else value

    assignments = {name: new_value(name) for name in names if name.lower() not in keys} | {
        name: value for name, value in _INSERTED.items() if not name.startswith("CREATE")
    }
    updated, inserted = _write_merge(
        session,
        action,
        (stage, names),
        assignments,
        f"EXISTS (SELECT 1 FROM {stage} s WHERE {match} AND ({changed}))",
        f"SELECT 1 FROM {session.relation} WHERE {match}",
    )
    return staged.result(insert_count=inserted, update_count=updated, duplicate_count=duplicates)


def _scd2_merge(session: Session, action: ActionContext) -> HandlerResult:
    """Close the active version of each changed key, then insert keys with no active version."""
    task = action.task
    staged, duplicates = _merge_stage(session, action)
    stage, names = staged.table, staged.names
    target = session.table
    match = _match(task.merge_key, target)
    changed = _changed(task.merge_compare_columns, target)
    assignments = {
        name: value
        for name, value in _INSERTED.items()
        if not name.startswith("CREATE") and name != "DELETE_FLAG"
    } | {"ACTIVE_FLAG": "'N'"}
    closed, inserted = _write_merge(
        session,
        action,
        (stage, names),
        assignments,
        f"{target}.ACTIVE_FLAG = 'Y' AND "
        f"EXISTS (SELECT 1 FROM {stage} s WHERE {match} AND ({changed}))",
        f"SELECT 1 FROM {session.relation} WHERE {match} AND {target}.ACTIVE_FLAG = 'Y'",
    )
    return staged.result(
        insert_count=inserted - closed,
        update_count=closed,
        rows_written=inserted + closed,
        duplicate_count=duplicates,
    )


def _write_merge(
    session: Session,
    action: ActionContext,
    staged: tuple[str, list[str]],
    assignments: dict[str, str],
    changed: str,
    present: str,
) -> tuple[int, int]:
    """Update the changed rows, then insert the staged keys that are not ``present``."""
    stage, names = staged
    relation = session.relation
    updated = session.count(f"SELECT COUNT(*) FROM {relation} WHERE {changed}", step="changed rows")
    listed = ", ".join(f"{name} = {value}" for name, value in assignments.items())
    session.run(
        f"UPDATE {relation} SET {listed} WHERE {changed}",
        _stamp(action),
        step="update the changed rows",
    )
    fault_point("sql.standard.after_update")
    where = f" WHERE NOT EXISTS ({present})"
    inserted = session.count(f"SELECT COUNT(*) FROM {stage} s{where}", step="new rows")
    base = session.row_id_base(inserted)
    _insert(session, action, stage, names, base, where)
    return updated, inserted


# Deleting


def _delete_rows(session: Session, action: ActionContext) -> HandlerResult:
    """Delete the target rows whose key the SELECT returns, or flag them deleted."""
    task = action.task
    present = {name.lower(): kind for name, kind in require_target(session)}
    if not task.hard_delete:
        check_soft(session)
    label = f"{session.action} {session.target}"
    names = select_columns(session, action)
    if unknown := [name for name in names if name.lower() not in present]:
        raise SqlGuardError(
            f"{label}: the SELECT returns {', '.join(unknown)}, which the target does not have; "
            "return the MERGE_KEY columns only"
        )
    returned = {name.lower() for name in names}
    if missing := [key for key in task.merge_key if key.lower() not in returned]:
        raise SqlGuardError(
            f"{label}: the SELECT does not return MERGE_KEY column(s) {', '.join(missing)}; "
            "return them"
        )
    stage = create_stage(session, [(name, present[name.lower()]) for name in names])
    fill_stage(session, action, stage, names)
    source = session.count(f"SELECT COUNT(*) FROM {stage}", step="source rows")
    refuse_null_keys(session, stage, task.merge_key)
    target, relation = session.table, session.relation
    matched = f"EXISTS (SELECT 1 FROM {stage} s WHERE {_match(task.merge_key, target)})"
    if not task.hard_delete:
        matched += f" AND {target}.ACTIVE_FLAG = 'Y' AND {target}.DELETE_FLAG = 'N'"
    count = session.count(f"SELECT COUNT(*) FROM {relation} WHERE {matched}", step="rows to delete")
    if task.hard_delete:
        session.run(f"DELETE FROM {relation} WHERE {matched}", step="delete the rows")
    else:
        session.run(
            f"UPDATE {relation} SET DELETE_FLAG = 'Y', ACTIVE_FLAG = 'N', UPDATE_DATE = :now, "
            "UPDATED_BY = :updated_by, PIPELINE_RUN_ID = :pipeline_run_id, "
            f"PIPELINE_ID = :pipeline_id, TASK_RUN_ID = :task_run_id WHERE {matched}",
            _stamp(action),
            step="flag the rows deleted",
        )
    return HandlerResult(source_count=source, delete_count=count)


_ACTIONS: dict[SqlAction, Callable[[Session, ActionContext], HandlerResult]] = {
    SqlAction.CREATE_TABLE: _create_table,
    SqlAction.SETUP_TABLE: setup_table,
    SqlAction.OVERWRITE_TABLE: _overwrite_table,
    SqlAction.APPEND_TABLE: _append_table,
    SqlAction.SCD1_MERGE: _scd1_merge,
    SqlAction.SCD2_MERGE: _scd2_merge,
    SqlAction.DROP_TABLE: drop_table,
    SqlAction.DELETE_ROWS: _delete_rows,
    SqlAction.CREATE_VIEW: create_view,
}
