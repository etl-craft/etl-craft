"""The writing SQL actions on a generic warehouse, in standard SQL only.

Every action first loads the SELECT into work tables, whose columns have the types
``columns.csv`` declares, so a value the target cannot hold fails before the target is touched.
The target is then written in one transaction with no DDL in it, because many databases commit
at every CREATE and DROP. Work tables are recorded in the Engine DB before they are created, so
the next try drops what a killed one left. Locks and erasures change the work tables too, and the
states of protected rows are stored in the target's own transaction.

Merges compare the columns themselves instead of a stored hash; ``EC_ROW_HASH`` stays NULL.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

from etl_craft.core.actor import Actor
from etl_craft.core.enums import ActorKind, SqlAction
from etl_craft.core.errors import SqlGuardError
from etl_craft.core.faults import fault_point
from etl_craft.core.protection_state import ProtectionRequest
from etl_craft.core.text import as_subquery
from etl_craft.dialects.warehouse.standard_rules import rule_problems, uploads_problem
from etl_craft.dialects.warehouse.uploads import writer_expression
from etl_craft.handlers.registry import HandlerResult
from etl_craft.handlers.sql.actions import create_view, drop_table, empties_target
from etl_craft.handlers.sql.context import ActionContext
from etl_craft.handlers.sql.creation import setup_table
from etl_craft.handlers.sql.deletes import check_soft
from etl_craft.handlers.sql.protection import MERGES
from etl_craft.handlers.sql.protection_columns import business_columns
from etl_craft.handlers.sql.session import Session
from etl_craft.handlers.sql.standard_erasure import drop_erased
from etl_craft.handlers.sql.standard_protection import (
    Blanks,
    StandardGuard,
    checked_controls,
    fill_kept,
    guard_for,
)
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
from etl_craft.handlers.sql.uploaded import admitted_uploads, upload_request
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
    if action.uploads and action.task.action == SqlAction.CREATE_TABLE:
        raise SqlGuardError(f"{label}: {uploads_problem(session.target)}")
    if problems := rule_problems(action.task.load_rules):
        raise SqlGuardError(f"{label}: " + "; ".join(problems))
    problem = session.dialect.unsuitable(session.conn.engine, session.schema)
    if problem is not None:
        raise SqlGuardError(f"{session.action} {session.target}: {problem}")
    if action.task.action not in MERGES | {SqlAction.DELETE_ROWS}:
        guard_for(session, action.task)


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
        f"EC_PIPELINE_RUN_ID, {int(context.pipeline_id)} AS EC_PIPELINE_ID, "
        f"{int(context.task_run_id)} AS EC_TASK_RUN_ID, {_numbered(base)} AS EC_ROW_ID "
        f"FROM {as_subquery(action.select_sql)} etl_src",
    )
    drop_erased(session, built)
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
    action.check_uploads(session, staged.table)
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
    action.check_uploads(session, staged.table)
    base = session.row_id_base(staged.rows)
    if empties_target(session, action):
        session.run(f"DELETE FROM {session.relation}", step="empty the target for a full refresh")
    else:
        session.run(
            f"DELETE FROM {session.relation} WHERE EC_TASK_RUN_ID = :task_run_id",
            {"task_run_id": action.context.task_run_id},
            step="clear this task run's previous append",
        )
    fault_point("sql.append.after_delete")
    _insert(session, action, staged.table, staged.names, base)
    fault_point("sql.append.after_insert")
    return staged.result(insert_count=staged.rows)


_INSERTED = {
    "EC_PIPELINE_RUN_ID": ":pipeline_run_id",
    "EC_PIPELINE_ID": ":pipeline_id",
    "EC_TASK_RUN_ID": ":task_run_id",
    "EC_CREATED_AT": ":now",
    "EC_CREATED_BY": ":updated_by",
    "EC_UPDATED_AT": ":now",
    "EC_UPDATED_BY": ":updated_by",
    "EC_DELETE_FLAG": "'N'",
    "EC_ACTIVE_FLAG": "'Y'",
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
    written = {"EC_PIPELINE_RUN_ID", *AUDIT_COLUMNS[action.task.action]}
    audit = {name: value for name, value in _INSERTED.items() if name in written}
    if action.uploads and action.task.action not in MERGES:
        present = {name.lower() for name, _ in session.target_columns()}
        writer = writer_expression(action.uploads, "s.UPLOAD_ID")
        audit |= dict.fromkeys(
            (name for name in ("EC_CREATED_BY", "EC_UPDATED_BY") if name.lower() in present), writer
        )
    columns = ", ".join((*names, *audit, "EC_ROW_ID"))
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


def _changed(columns: Sequence[str], target: str) -> str:
    """Compare columns so that NULL equals NULL."""
    parts = []
    for column in columns:
        old, new = f"{target}.{column}", f"s.{column}"
        parts.append(f"{old} <> {new}")
        parts.append(f"({old} IS NULL AND {new} IS NOT NULL)")
        parts.append(f"({old} IS NOT NULL AND {new} IS NULL)")
    return " OR ".join((*parts, f"{target}.EC_DELETE_FLAG = 'Y'"))


@dataclass(frozen=True)
class _Merged:
    """What one source, the SELECT or one uploaded file, changed in the target."""

    updated: int
    inserted: int
    duplicates: int


def _merge(session: Session, action: ActionContext) -> HandlerResult:
    """Merge the SELECT's rows, each uploaded file by itself and in its steward's name."""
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
    label = f"{action.context.pipeline_code}.{action.context.task_code}"
    blanks = checked_controls(session, staged.table, task, label)
    if action.uploads:
        return _uploaded_merge(session, action, staged, blanks)
    guard = guard_for(session, task)
    if guard is not None:
        writer = Actor(action.user, ActorKind.SYSTEM)
        guard.request = ProtectionRequest.create(writer, f"ETL {task.action}")
    merged = _merge_source(session, action, staged, blanks, guard)
    return _merge_result(action, staged, [merged], [guard] if guard is not None else [])


def _uploaded_merge(
    session: Session, action: ActionContext, staged: Staged, blanks: Blanks
) -> HandlerResult:
    """Commit each file's merge, and then its events, before the next one starts."""
    # Imported here: protection_recovery imports the SQL package, which imports this module.
    from etl_craft.handlers.protection_recovery import committed

    inputs = admitted_uploads(action)
    action.check_uploads(session, staged.table)
    store = session.protection_store
    assert store is not None
    merged, guards = [], []
    for upload in inputs:
        guard = guard_for(session, action.task)
        request = upload_request(upload, action.now)
        if guard is None:
            guard = StandardGuard(session, action.task)
            guard.enable(request)
        guard.request = request
        part = f"(SELECT * FROM {staged.table} WHERE UPLOAD_ID = {int(upload.upload_id)}) etl_part"
        writer = replace(action, user=upload.account)
        merged.append(_merge_source(session, writer, replace(staged, table=part), blanks, guard))
        guards.append(guard)
        fault_point("sql.standard.before_commit")
        session.conn.commit()
        committed(store, session.target, session.protection_requests)
        session.protection_requests.clear()
    return _merge_result(action, staged, merged, guards)


def _merge_result(
    action: ActionContext, staged: Staged, merged: list[_Merged], guards: list[StandardGuard]
) -> HandlerResult:
    updated, inserted = sum(m.updated for m in merged), sum(m.inserted for m in merged)
    versioned = action.task.action == SqlAction.SCD2_MERGE
    held = sum(guard.rejected_rows for guard in guards)
    # An SCD2 change closes one version and inserts the next: it is one update, two rows.
    result = staged.result(
        insert_count=inserted - updated if versioned else inserted,
        update_count=updated,
        rows_written=inserted + updated if versioned else None,
        duplicate_count=sum(m.duplicates for m in merged) if action.task.dedupe_order else None,
    )
    if not guards:
        return result
    return replace(
        result, reject_count=(staged.rejected or 0) + held, variables=_protected_counts(guards)
    )


def _protected_counts(guards: Sequence[StandardGuard]) -> dict[str, object]:
    """Return how much the locks held back."""
    return {
        "PROTECTED_ROWS": sum(guard.prevented_rows for guard in guards),
        "PROTECTED_VALUES": sum(guard.prevented_values for guard in guards),
    }


def _merge_source(
    session: Session,
    action: ActionContext,
    staged: Staged,
    blanks: Blanks,
    guard: StandardGuard | None,
) -> _Merged:
    """Merge one source: one row per key, without what locks hold back, in one transaction."""
    task = action.task
    stage, duplicates = _keyed_stage(session, action, staged.table, staged.types)
    compared: Sequence[str] = task.merge_compare_columns
    if guard is not None:
        guard.apply(stage, blanks, action.stamp)
        if action.uploads:
            # A person's file changes any column, not only those the loads compare.
            keys = {key.lower() for key in task.merge_key}
            compared = [n for n in business_columns(staged.names) if n not in keys]
    if task.preserve_target:
        fill_kept(session, stage, task, blanks)
    write = _scd1_write if task.action == SqlAction.SCD1_MERGE else _scd2_write
    updated, inserted = write(session, action, (stage, staged.names), compared)
    if guard is not None:
        guard.stamp()
    return _Merged(updated, inserted, duplicates)


def _scd1_write(
    session: Session, action: ActionContext, staged: tuple[str, list[str]], compared: Sequence[str]
) -> tuple[int, int]:
    """Update changed rows in place, then insert the keys the target does not have."""
    stage, names = staged
    target = session.table
    match = _match(action.task.merge_key, target)
    keys = {key.lower() for key in action.task.merge_key}
    assignments = {
        name: f"(SELECT s.{name} FROM {stage} s WHERE {match})"
        for name in names
        if name.lower() not in keys
    } | {name: value for name, value in _INSERTED.items() if not name.startswith("EC_CREATED")}
    return _write_merge(
        session,
        action,
        staged,
        assignments,
        f"EXISTS (SELECT 1 FROM {stage} s WHERE {match} AND ({_changed(compared, target)}))",
        f"SELECT 1 FROM {session.relation} WHERE {match}",
    )


def _scd2_write(
    session: Session, action: ActionContext, staged: tuple[str, list[str]], compared: Sequence[str]
) -> tuple[int, int]:
    """Close the active version of each changed key, then insert keys with no active version."""
    stage = staged[0]
    target = session.table
    match = _match(action.task.merge_key, target)
    assignments = {
        name: value
        for name, value in _INSERTED.items()
        if not name.startswith("EC_CREATED") and name != "EC_DELETE_FLAG"
    } | {"EC_ACTIVE_FLAG": "'N'"}
    return _write_merge(
        session,
        action,
        staged,
        assignments,
        f"{target}.EC_ACTIVE_FLAG = 'Y' AND "
        f"EXISTS (SELECT 1 FROM {stage} s WHERE {match} AND ({_changed(compared, target)}))",
        f"SELECT 1 FROM {session.relation} WHERE {match} AND {target}.EC_ACTIVE_FLAG = 'Y'",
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
    guard = guard_for(session, task)
    stage = create_stage(session, [(name, present[name.lower()]) for name in names])
    fill_stage(session, action, stage, names)
    action.check_uploads(session, stage)
    source = session.count(f"SELECT COUNT(*) FROM {stage}", step="source rows")
    refuse_null_keys(session, stage, task.merge_key)
    request = guard.hold_back_deletes(stage, hard=task.hard_delete) if guard else None
    target, relation = session.table, session.relation
    matched = f"EXISTS (SELECT 1 FROM {stage} s WHERE {_match(task.merge_key, target)})"
    if not task.hard_delete:
        matched += f" AND {target}.EC_ACTIVE_FLAG = 'Y' AND {target}.EC_DELETE_FLAG = 'N'"
    count = session.count(f"SELECT COUNT(*) FROM {relation} WHERE {matched}", step="rows to delete")
    if task.hard_delete:
        session.run(f"DELETE FROM {relation} WHERE {matched}", step="delete the rows")
    else:
        session.run(
            f"UPDATE {relation} SET EC_DELETE_FLAG = 'Y', EC_ACTIVE_FLAG = 'N', EC_UPDATED_AT = "
            f":now, "
            "EC_PIPELINE_RUN_ID = :pipeline_run_id, EC_PIPELINE_ID = :pipeline_id, "
            f"EC_TASK_RUN_ID = :task_run_id{_deleted_by(session, action, stage, request)} "
            f"WHERE {matched}",
            {**_stamp(action), "etl_request": request},
            step="flag the rows deleted",
        )
    result = HandlerResult(source_count=source, delete_count=count)
    return replace(result, variables=_protected_counts([guard])) if guard else result


def _deleted_by(session: Session, action: ActionContext, stage: str, request: str | None) -> str:
    """Return the assignments that say who deleted a row, and under which protection request."""
    stamped = "" if request is None else ", EC_PROTECTION_REQUEST_ID = :etl_request"
    if not action.uploads:
        return f", EC_UPDATED_BY = :updated_by{stamped}"
    match = _match(action.task.merge_key, session.table)
    upload = f"(SELECT MAX(s.UPLOAD_ID) FROM {stage} s WHERE {match})"
    writer = writer_expression(action.uploads, upload)
    return f", EC_UPDATED_BY = {writer}, UPLOAD_ID = {upload}{stamped}"


_ACTIONS: dict[SqlAction, Callable[[Session, ActionContext], HandlerResult]] = {
    SqlAction.CREATE_TABLE: _create_table,
    SqlAction.SETUP_TABLE: setup_table,
    SqlAction.OVERWRITE_TABLE: _overwrite_table,
    SqlAction.APPEND_TABLE: _append_table,
    SqlAction.SCD1_MERGE: _merge,
    SqlAction.SCD2_MERGE: _merge,
    SqlAction.DROP_TABLE: drop_table,
    SqlAction.DELETE_ROWS: _delete_rows,
    SqlAction.CREATE_VIEW: create_view,
}
