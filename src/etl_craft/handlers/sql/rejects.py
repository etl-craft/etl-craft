"""Screen staged rows through ``CFG_LOAD_RULES`` and strict default type checks (S7.CF).

Every ``APPEND_TABLE``, ``OVERWRITE_TABLE``, ``SCD1_MERGE``, and ``SCD2_MERGE`` task runs through
this module before writing its target, delegating the shared SQL screening and reject-table logic
to ``etl_craft.warehouse.screening``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

from sqlalchemy.exc import SQLAlchemyError

from etl_craft.core.enums_load_rules import LoadAction
from etl_craft.core.errors import HandlerError, SqlGuardError
from etl_craft.core.load_rules import LoadRuleCount, composite_duplicate_key_problem
from etl_craft.dialects.warehouse.load_rules import ColumnPlan, needs_default_check
from etl_craft.dialects.warehouse.rule_rejects import REJECT_AUDIT as REJECT_AUDIT
from etl_craft.handlers.sql.session import Session
from etl_craft.handlers.sql.spec import SqlTask
from etl_craft.handlers.sql.tables import require_target
from etl_craft.warehouse.screening import (
    RejectSaveRequest,
    ScreenMod,
    ScreenShape,
    build_screening_sql,
    collect_counts,
    exceeded_limits,
    fail_error,
    over_limit_error,
    save_rejects,
)


def _target_shape(session: Session, stage: str, task: SqlTask) -> ScreenShape:
    require_target(session)
    physical = session.column_types(session.target)
    declared = {
        name.lower(): (data_type, is_null) for name, data_type, is_null in task.declared_columns
    }
    target_types = {
        name: declared[name][0] if name in declared else kind for name, kind in physical.items()
    }
    for name, (data_type, _) in declared.items():
        target_types.setdefault(name, data_type)
    stage_cols = session.columns(stage)
    names = [name for name, _ in stage_cols if name.lower() != "ec_row_hash"]
    stage_types = session.column_types(stage)
    source_types = {
        name.lower(): stage_types.get(name.lower(), kind)
        for name, kind in stage_cols
        if name.lower() != "ec_row_hash"
    }
    named = {name.lower(): name for name in names}
    task_label = task.label or f"{session.action} {session.target}"
    missing_keys = [key for key in task.merge_key if key.lower() not in named]
    if missing_keys:
        returned = ", ".join(names) if names else "(no columns)"
        missing = ", ".join(repr(key) for key in missing_keys)
        raise SqlGuardError(
            f"{task_label}: MERGE_KEY column(s) {missing} not returned by the SELECT "
            f"(SELECT returned: {returned}); return {missing} from the SELECT or update MERGE_KEY"
        )
    for rule in task.load_rules:
        if problem := composite_duplicate_key_problem(
            task_label, rule.column_name, rule.problem, task.merge_key
        ):
            raise SqlGuardError(problem)
    keys = [named[key.lower()] for key in task.merge_key]
    not_null = session.not_null_columns(session.target) | {
        name for name, (_, is_null) in declared.items() if is_null == "N"
    }
    not_null -= {key.lower() for key in keys}
    kept_from = session.target if task.preserve_target and not_null else None
    return ScreenShape(
        names, source_types, target_types, physical, not_null, keys, kept_from=kept_from
    )


def needs_screening(session: Session, stage: str, task: SqlTask) -> bool:
    """Return whether ``stage`` needs a screening pass for ``task`` on this warehouse."""
    if task.load_rules:
        return True
    shape = _target_shape(session, stage, task)
    for name in shape.names:
        low = name.lower()
        target_type = shape.target_types.get(low)
        source_type = shape.source_types.get(low)
        if target_type is None or source_type is None:
            continue
        if needs_default_check(
            session.dialect, target_type, source_type, shape.physical_types.get(low)
        ):
            return True
    return False


def screen(
    session: Session,
    stage: str,
    task: SqlTask,
    source: int,
    stamp: Mapping[str, object],
) -> tuple[str, int | None, tuple[LoadRuleCount, ...]]:
    """Screen staged rows through load rules and strict defaults.

    Return ``(kept_stage, reject_count_or_none, load_rule_counts)``.
    """
    shape = _target_shape(session, stage, task)
    has_rules = bool(task.load_rules)
    if not has_rules and not any(
        shape.target_types.get(n.lower()) is not None
        and shape.source_types.get(n.lower()) is not None
        and needs_default_check(
            session.dialect,
            shape.target_types[n.lower()],
            shape.source_types[n.lower()],
            shape.physical_types.get(n.lower()),
        )
        for n in shape.names
    ):
        return stage, None, ()

    checked, _, mods = _build_checked(session, stage, task, shape)
    counts = collect_counts(session.run, checked, mods)
    fail_rows = sum(c.row_count for c in counts if c.action == LoadAction.FAIL)
    rejected = sum(c.row_count for c in counts if c.action == LoadAction.REJECT)
    label = f"{session.action} {session.target}"

    if fail_rows > 0:
        failure = fail_error(session.run, session.dialect, label, checked, counts, source)
        session.drop(checked)
        raise failure

    over_rules = exceeded_limits(task.load_rules, counts, source)
    if over_rules:
        if task.skip_rejects_over_limit:
            failure = over_limit_error(
                session.run,
                session.dialect,
                label,
                checked,
                over_rules,
                (source, counts, "nothing was written"),
            )
            session.drop(checked)
            raise failure
        rejects = save(session, checked, shape.names, rejected, stamp)
        written = f"the target was not written; the rows are in {rejects}"
        failure = over_limit_error(
            session.run, session.dialect, label, checked, over_rules, (source, counts, written)
        )
        session.failure_to_commit = failure
        raise failure

    if has_rules:
        save(session, checked, shape.names, rejected, stamp)

    fits = [f"etl_val_{i} AS {name}" for i, name in enumerate(shape.names)]
    kept = session.scratch("kept")
    session.create_scratch(
        kept,
        f"SELECT {', '.join(fits)} FROM {checked} WHERE etl_action IS NULL",
        step="keep the rows that fit, cast to the target's types",
    )
    session.drop(checked)
    session.drop(stage)
    return kept, (rejected if has_rules else None), counts


def diagnose_write_failure(
    session: Session,
    task: SqlTask,
    original: HandlerError,
    *,
    restage: Callable[[], str],
) -> None:
    """After a native write refusal, inspect staged rows and raise a named load failure."""
    try:
        if session.dialect.replace_strategy == "transactional":
            session.conn.rollback()
        diag_stage = restage()
        shape = _target_shape(session, diag_stage, task)
        source = session.count(
            f"SELECT COUNT(*) FROM {diag_stage}", step="source rows after refusal"
        )
        checked, _, mods = _build_checked(session, diag_stage, task, shape)
        counts = collect_counts(session.run, checked, mods)
        fail_rows = sum(c.row_count for c in counts if c.action == LoadAction.FAIL)
        if fail_rows > 0:
            label = f"{session.action} {session.target}"
            failure = fail_error(session.run, session.dialect, label, checked, counts, source)
            session.drop(checked)
            session.drop(diag_stage)
            raise failure from original
        session.drop(checked)
        session.drop(diag_stage)
    except SqlGuardError:
        raise
    except (HandlerError, SQLAlchemyError, OSError):
        raise original from None
    raise original


def _build_checked(
    session: Session, stage: str, task: SqlTask, shape: ScreenShape
) -> tuple[str, dict[str, ColumnPlan], list[ScreenMod]]:
    body, plans, mods = build_screening_sql(
        session.dialect,
        session.conn,
        stage,
        task.load_rules,
        shape,
        dedupe_order=task.dedupe_order,
    )
    session.dialect.prepare_screening(session.conn, body)
    helper = session.dialect.input_validity_function(session.conn) or session.dialect.safe_cast
    checked = session.scratch("checked")
    session.create_scratch(
        checked,
        body,
        step=f"screen staged rows against load rules with {helper}",
    )
    return checked, plans, mods


def save(
    session: Session, checked: str, names: list[str], rejected: int, stamp: Mapping[str, object]
) -> str:
    """Add ``checked``'s rejected rows to this task run's; the first call clears earlier ones."""
    rejects = f"{session.target}__rejects"
    present = {name.lower() for name, _ in session.columns(rejects)}
    saved = save_rejects(
        RejectSaveRequest(
            dialect=session.dialect,
            target=session.target,
            checked=checked,
            names=names,
            rejected=rejected,
            stamp=stamp,
            task_run_id=session.task_run_id,
            clear=not session.rejects_cleared,
            existing_columns=present,
            run_query=session.run,
            create_side_table=lambda tbl, sql: session.create_side_table(
                tbl, sql, step=f"create {tbl}"
            ),
        )
    )
    session.rejects_cleared = True
    return saved
