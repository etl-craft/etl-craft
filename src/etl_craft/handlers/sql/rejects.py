"""Screen staged rows through ``CFG_LOAD_RULES`` and strict default type checks (S7.CF).

Every ``APPEND_TABLE``, ``OVERWRITE_TABLE``, ``SCD1_MERGE``, and ``SCD2_MERGE`` task runs through
this module before writing its target:

- Without load rules, screening runs only when at least one column needs a check the warehouse
  would not enforce by itself (over-long text on DuckDB/Iceberg/Databricks, strict ISO 8601
  dates/timestamps from text, exponents or 20-digit overflows in whole numbers/decimals, or
  boolean text normalization). When no column needs one, no extra statement runs.
- With load rules, each ``(column, problem)`` uses the rule naming that column or else the
  wildcard rule (or the default: ``LOAD`` for ``VALUE_CHANGES``, ``FAIL`` for all others).
- Precedence within one row: ``FAIL`` beats ``REJECT``, and ``REJECT`` beats ``TRIM`` and
  ``SET_NULL``; the first problem met is the one counted.
- Required columns (``NULL_VALUE``) and merge keys (``NULL_KEY``, ``DUPLICATE_KEY``) are checked
  on the transformed values the table would store.
- Per-rule ``ROW_LIMIT`` counts every row that rule acts on (``REJECT``, ``TRIM``, ``SET_NULL``).
  Over any limit, the target is not written, rejected rows are still saved unless
  ``SKIP_REJECTS_OVER_LIMIT``, and the counts commit with the failed attempt's outcome.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError

from etl_craft.core.enums_load_rules import LIMIT_REQUIRED_ACTIONS, LoadAction, LoadProblem
from etl_craft.core.errors import HandlerError, SqlGuardError
from etl_craft.core.load_rules import (
    LoadRule,
    LoadRuleCount,
    composite_duplicate_key_problem,
    resolve_rule,
)
from etl_craft.dialects.warehouse.base import REJECT_AUDIT as REJECT_AUDIT
from etl_craft.dialects.warehouse.load_rules import (
    ColumnPlan,
    ColumnPlanOptions,
    build_column_plan,
    needs_default_check,
)
from etl_craft.handlers.sql.session import Session
from etl_craft.handlers.sql.spec import SqlTask
from etl_craft.handlers.sql.tables import require_target

_Check = tuple[str, str, LoadProblem, LoadAction, str]
"""(sql_condition, column_name, problem, action, reason)."""

_Mod = tuple[str, str, LoadProblem, LoadAction, str]
"""(alias, column_name, problem, action, sql_condition) for TRIM / SET_NULL counters."""


@dataclass(frozen=True)
class _TargetShape:
    """Resolved target types, nullability, and stage columns."""

    names: list[str]
    source_types: dict[str, str]
    target_types: dict[str, str]
    physical_types: dict[str, str]
    not_null: set[str]
    keys: list[str]


def _target_shape(session: Session, stage: str, task: SqlTask) -> _TargetShape:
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
    names = [name for name, _ in stage_cols if name.lower() != "hash_key"]
    stage_types = session.column_types(stage)
    source_types = {
        name.lower(): stage_types.get(name.lower(), kind)
        for name, kind in stage_cols
        if name.lower() != "hash_key"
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
    return _TargetShape(names, source_types, target_types, physical, not_null, keys)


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
    counts = _collect_counts(session, checked, mods)
    fail_rows = sum(c.row_count for c in counts if c.action == LoadAction.FAIL)
    rejected = sum(c.row_count for c in counts if c.action == LoadAction.REJECT)

    if fail_rows > 0:
        failure = _fail_error(session, checked, counts, source)
        session.drop(checked)
        raise failure

    over_rules = _exceeded_limits(task.load_rules, counts, source)
    if over_rules:
        if task.skip_rejects_over_limit:
            failure = _over_limit_error(
                session, checked, over_rules, source, counts, "nothing was written"
            )
            session.drop(checked)
            raise failure
        rejects = _save(session, checked, shape.names, rejected, stamp)
        written = f"the target was not written; the rows are in {rejects}"
        failure = _over_limit_error(session, checked, over_rules, source, counts, written)
        session.failure_to_commit = failure
        raise failure

    if has_rules:
        _save(session, checked, shape.names, rejected, stamp)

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
    """After a native write refusal, inspect staged rows and raise a named load failure.

    Never inspects ``original``'s message text. If rollback, restaging or inspection fails,
    or if no load-rule problem is found, re-raises ``original`` unchanged.
    """
    try:
        if session.dialect.replace_strategy == "transactional":
            session.conn.rollback()
        diag_stage = restage()
        shape = _target_shape(session, diag_stage, task)
        source = session.count(
            f"SELECT COUNT(*) FROM {diag_stage}", step="source rows after refusal"
        )
        checked, _, mods = _build_checked(session, diag_stage, task, shape)
        counts = _collect_counts(session, checked, mods)
        fail_rows = sum(c.row_count for c in counts if c.action == LoadAction.FAIL)
        if fail_rows > 0:
            failure = _fail_error(session, checked, counts, source)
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
    session: Session, stage: str, task: SqlTask, shape: _TargetShape
) -> tuple[str, dict[str, ColumnPlan], list[_Mod]]:
    """Build the three-pass screening query (value checks, stored-value NULLs, duplicate keys)."""
    text_type = session.dialect.string_type
    pass1, plans, mods, bad_indices = _pass1_sql(session, stage, task.load_rules, shape, text_type)
    p2_fail, p2_reject = _pass2_checks(task.load_rules, shape, bad_indices)
    body = _wrap_pass2(pass1, shape.names, mods, p2_fail, p2_reject, text_type)
    body = _pass3_dedupe(body, task, shape, mods, text_type)
    session.dialect.prepare_screening(session.conn, body)
    helper = session.dialect.input_validity_function(session.conn) or session.dialect.safe_cast
    checked = session.scratch("checked")
    session.create_scratch(
        checked,
        body,
        step=f"screen staged rows against load rules with {helper}",
    )
    return checked, plans, mods


def _pass1_sql(
    session: Session,
    stage: str,
    rules: tuple[LoadRule, ...],
    shape: _TargetShape,
    text_type: str,
) -> tuple[str, dict[str, ColumnPlan], list[_Mod], set[int]]:
    named_empty_cols = {
        r.column_name.lower()
        for r in rules
        if r.problem == LoadProblem.EMPTY_TEXT and r.column_name is not None
    }
    p2_cols = shape.not_null | {k.lower() for k in shape.keys}
    plans: dict[str, ColumnPlan] = {}
    fail_checks: list[_Check] = []
    reject_checks: list[_Check] = []
    mods: list[_Mod] = []
    val_exprs: list[str] = []
    bad_selects: list[str] = []
    bad_indices: set[int] = set()
    for i, name in enumerate(shape.names):
        low = name.lower()
        target_type = shape.target_types.get(low)
        source_type = shape.source_types.get(low)
        if target_type is None or source_type is None:
            val_exprs.append(f"s.{name} AS etl_val_{i}")
            continue
        date_rule = resolve_rule(rules, name, LoadProblem.BAD_DATE)
        vc_rule = resolve_rule(rules, name, LoadProblem.VALUE_CHANGES)
        opts = ColumnPlanOptions(
            named_empty_text=low in named_empty_cols,
            date_format=date_rule.date_format,
            time_zone=date_rule.time_zone,
            check_value_changes=vc_rule.action != LoadAction.LOAD,
        )
        plan = build_column_plan(
            session.dialect, f"s.{name}", target_type, source_type, opts, conn=session.conn
        )
        plans[low] = plan
        val_exprs.append(f"{_value_expression(plan, rules, name, i, mods)} AS etl_val_{i}")
        col_bad: list[str] = []
        for problem, (cond, reason) in plan.problem_conditions.items():
            eff = resolve_rule(rules, name, problem)
            if eff.action == LoadAction.FAIL:
                fail_checks.append((cond, name, problem, LoadAction.FAIL, reason))
                col_bad.append(cond)
            elif eff.action == LoadAction.REJECT:
                reject_checks.append((cond, name, problem, LoadAction.REJECT, reason))
                col_bad.append(cond)
        if col_bad and low in p2_cols:
            bad_indices.add(i)
            bad_selects.append(
                f"CASE WHEN ({' OR '.join(col_bad)}) THEN 1 ELSE 0 END AS etl_bad_{i}"
            )
    ordered = fail_checks + reject_checks
    mod_selects = [
        f"CASE WHEN {cond} THEN 1 ELSE 0 END AS {alias}" for alias, _, _, _, cond in mods
    ]
    pass1_cols = (
        [f"s.{n}" for n in shape.names]
        + val_exprs
        + mod_selects
        + bad_selects
        + [
            f"{_case(ordered, 3, text_type)} AS etl_action",
            f"{_case(ordered, 2, text_type)} AS etl_problem",
            f"{_case(ordered, 1, text_type)} AS etl_column",
            f"{_case(ordered, 4, text_type)} AS etl_reason",
        ]
    )
    return f"SELECT {', '.join(pass1_cols)} FROM {stage} s", plans, mods, bad_indices


def _pass2_checks(
    rules: tuple[LoadRule, ...], shape: _TargetShape, bad_indices: set[int]
) -> tuple[list[_Check], list[_Check]]:
    name_to_idx = {n.lower(): i for i, n in enumerate(shape.names)}
    p2_fail: list[_Check] = []
    p2_reject: list[_Check] = []
    for key in shape.keys:
        idx = name_to_idx[key.lower()]
        eff = resolve_rule(rules, key, LoadProblem.NULL_KEY)
        cond = (
            f"(p1.etl_val_{idx} IS NULL AND p1.etl_bad_{idx} = 0)"
            if idx in bad_indices
            else f"p1.etl_val_{idx} IS NULL"
        )
        entry = (cond, key, LoadProblem.NULL_KEY, eff.action, "NULL_KEY: NULL in MERGE_KEY")
        (p2_fail if eff.action == LoadAction.FAIL else p2_reject).append(entry)
    for name in shape.names:
        low = name.lower()
        if low in shape.not_null:
            idx = name_to_idx[low]
            eff = resolve_rule(rules, name, LoadProblem.NULL_VALUE)
            cond = (
                f"(p1.etl_val_{idx} IS NULL AND p1.etl_bad_{idx} = 0)"
                if idx in bad_indices
                else f"p1.etl_val_{idx} IS NULL"
            )
            entry = (
                cond,
                name,
                LoadProblem.NULL_VALUE,
                eff.action,
                "NULL_VALUE: NULL in a NOT NULL column",
            )
            (p2_fail if eff.action == LoadAction.FAIL else p2_reject).append(entry)
    return p2_fail, p2_reject


def _pass3_dedupe(
    body: str, task: SqlTask, shape: _TargetShape, mods: list[_Mod], text_type: str
) -> str:
    if not shape.keys or task.dedupe_order is not None:
        return body
    dup_eff = resolve_rule(task.load_rules, shape.keys[0], LoadProblem.DUPLICATE_KEY)
    if dup_eff.action not in {LoadAction.FAIL, LoadAction.REJECT}:
        return body
    name_to_idx = {n.lower(): i for i, n in enumerate(shape.names)}
    key_label = ", ".join(shape.keys)
    key_vals = ", ".join(f"etl_val_{name_to_idx[k.lower()]}" for k in shape.keys)
    twice = (
        "etl_action IS NULL AND COUNT(CASE WHEN etl_action IS NULL THEN 1 END) "
        f"OVER (PARTITION BY {key_vals}) > 1"
    )
    passthrough = (
        shape.names
        + [f"etl_val_{i}" for i in range(len(shape.names))]
        + [alias for alias, _, _, _, _ in mods]
    )
    act_lit = dup_eff.action.value
    return (
        f"SELECT {', '.join(passthrough)}, "
        f"CAST(CASE WHEN {twice} THEN '{act_lit}' ELSE etl_action END AS {text_type}) "
        "AS etl_action, "
        f"CAST(CASE WHEN {twice} THEN '{LoadProblem.DUPLICATE_KEY.value}' "
        f"ELSE etl_problem END AS {text_type}) AS etl_problem, "
        f"CAST(CASE WHEN {twice} THEN '{key_label}' ELSE etl_column END AS {text_type}) "
        "AS etl_column, "
        f"CAST(CASE WHEN {twice} THEN 'DUPLICATE_KEY: MERGE_KEY returned more than once' "
        f"ELSE etl_reason END AS {text_type}) AS etl_reason "
        f"FROM ({body}) p3"
    )


def _value_expression(
    plan: ColumnPlan, rules: tuple[LoadRule, ...], name: str, col_idx: int, mods: list[_Mod]
) -> str:
    """Build the transformed target-typed SQL expression for one column, recording TRIM/SET_NULL."""
    set_null_conds: list[str] = []
    trim_cond: str | None = None
    for problem, (cond, _) in plan.problem_conditions.items():
        eff = resolve_rule(rules, name, problem)
        if eff.action == LoadAction.SET_NULL:
            set_null_conds.append(cond)
            mods.append((f"etl_mod_{len(mods)}", name, problem, LoadAction.SET_NULL, cond))
        elif eff.action == LoadAction.TRIM and plan.trimmed_expr is not None:
            trim_cond = cond
            mods.append((f"etl_mod_{len(mods)}", name, problem, LoadAction.TRIM, cond))
    expr = plan.valid_expr
    if trim_cond is not None and plan.trimmed_expr is not None:
        expr = f"CASE WHEN {trim_cond} THEN {plan.trimmed_expr} ELSE {expr} END"
    if set_null_conds:
        combined = " OR ".join(set_null_conds)
        expr = f"CASE WHEN {combined} THEN NULL ELSE {expr} END"
    return expr


def _wrap_pass2(
    pass1: str,
    names: list[str],
    mods: list[_Mod],
    p2_fail: list[_Check],
    p2_reject: list[_Check],
    text_type: str,
) -> str:
    """Merge pass-2 NULL checks with pass-1 outcomes preserving FAIL > REJECT precedence."""
    if not p2_fail and not p2_reject:
        return pass1
    passthrough = (
        [f"p1.{n}" for n in names]
        + [f"p1.etl_val_{i}" for i in range(len(names))]
        + [f"p1.{alias}" for alias, _, _, _, _ in mods]
    )

    # Precedence: pass1 FAIL -> pass2 FAIL -> pass1 REJECT -> pass2 REJECT -> NULL.
    def _pick(part_idx: int, p1_col: str) -> str:
        branches = [f"WHEN p1.etl_action = 'FAIL' THEN p1.{p1_col}"]
        for chk in p2_fail:
            val = str(chk[part_idx])
            branches.append(f"WHEN {chk[0]} THEN '{val.replace(chr(39), chr(39) * 2)}'")
        branches.append(f"WHEN p1.etl_action = 'REJECT' THEN p1.{p1_col}")
        for chk in p2_reject:
            val = str(chk[part_idx])
            branches.append(f"WHEN {chk[0]} THEN '{val.replace(chr(39), chr(39) * 2)}'")
        return f"CAST(CASE {' '.join(branches)} END AS {text_type})"

    return (
        f"SELECT {', '.join(passthrough)}, "
        f"{_pick(3, 'etl_action')} AS etl_action, "
        f"{_pick(2, 'etl_problem')} AS etl_problem, "
        f"{_pick(1, 'etl_column')} AS etl_column, "
        f"{_pick(4, 'etl_reason')} AS etl_reason "
        f"FROM ({pass1}) p1"
    )


def _collect_counts(session: Session, checked: str, mods: list[_Mod]) -> tuple[LoadRuleCount, ...]:
    """Query per-(column, problem, action) row counts from the checked scratch table."""
    counts: list[LoadRuleCount] = []
    rows = session.run(
        f"SELECT etl_column, etl_problem, etl_action, COUNT(*) AS n "
        f"FROM {checked} WHERE etl_action IS NOT NULL "
        "GROUP BY etl_column, etl_problem, etl_action "
        "ORDER BY etl_column, etl_problem, etl_action",
        step="count rows per load-rule problem and action",
    ).all()
    for col, prob, act, n in rows:
        if int(n) > 0:
            counts.append(
                LoadRuleCount(str(col), LoadProblem(str(prob)), LoadAction(str(act)), int(n))
            )
    if mods:
        sums = ", ".join(
            f"COALESCE(SUM(CASE WHEN etl_action IS NULL THEN {alias} ELSE 0 END), 0)"
            for alias, _, _, _, _ in mods
        )
        row = session.run(
            f"SELECT {sums} FROM {checked}",
            step="count rows modified by TRIM and SET_NULL rules",
        ).one()
        for idx, (_, col, prob, act, _) in enumerate(mods):
            n = int(row[idx])
            if n > 0:
                counts.append(LoadRuleCount(col, prob, act, n))
    return tuple(counts)


def _exceeded_limits(
    rules: tuple[LoadRule, ...], counts: tuple[LoadRuleCount, ...], source: int
) -> list[tuple[LoadRule, int, int]]:
    """Return every rule whose acted-on row count exceeds its ``ROW_LIMIT``."""
    over: list[tuple[LoadRule, int, int]] = []
    named_for = {(r.column_name.lower(), r.problem) for r in rules if r.column_name is not None}
    for rule in rules:
        if rule.action not in LIMIT_REQUIRED_ACTIONS or rule.row_limit is None:
            continue
        acted = 0
        for item in counts:
            if item.problem != rule.problem or item.action != rule.action:
                continue
            if rule.column_name is not None:
                if item.column_name.lower() == rule.column_name.lower():
                    acted += item.row_count
            elif (item.column_name.lower(), rule.problem) not in named_for:
                acted += item.row_count
        allowed = rule.row_limit.rows(source)
        if acted > allowed:
            over.append((rule, acted, allowed))
    return over


def _fail_error(
    session: Session,
    checked: str,
    counts: tuple[LoadRuleCount, ...],
    source: int,
) -> SqlGuardError:
    """Return a refusal naming the failing column, problem, sample offending value, and remedy."""
    samples = session.run(
        f"SELECT etl_column, etl_problem, etl_reason, COUNT(*) FROM {checked} "
        "WHERE etl_action = 'FAIL' "
        "GROUP BY etl_column, etl_problem, etl_reason "
        "ORDER BY COUNT(*) DESC, etl_column, etl_problem LIMIT 5",
        step="most common failing load problems",
    ).all()
    first_col = str(samples[0][0]) if samples else ""
    sample_val = ""
    if first_col and "," not in first_col:
        found = session.run(
            f"SELECT CAST({first_col} AS {session.dialect.string_type}) FROM {checked} "
            "WHERE etl_action = 'FAIL' AND etl_column = :col LIMIT 1",
            {"col": first_col},
            step="sample offending value",
        ).scalar_one_or_none()
        if found is not None:
            sample_val = f" (sample value: {str(found)[:80]!r})"
    summary = "; ".join(f"{col} {reason} ({n} rows)" for col, _, reason, n in samples)
    total_fail = sum(c.row_count for c in counts if c.action == LoadAction.FAIL)
    return SqlGuardError(
        f"{session.action} {session.target}: {total_fail} of {source} row(s) failed load checks"
        f"{sample_val}: {summary}. Fix the source or SELECT, or add a rule in "
        "config/load_rules.csv",
        load_rule_counts=counts,
    )


def _over_limit_error(
    session: Session,
    checked: str,
    over_rules: list[tuple[LoadRule, int, int]],
    source: int,
    counts: tuple[LoadRuleCount, ...],
    written: str,
) -> SqlGuardError:
    """Return the error for one or more load rules exceeding their ``ROW_LIMIT``."""
    parts = [
        f"{rule.column_name or 'all columns'} {rule.problem.value}/{rule.action.value}: "
        f"{acted} of {source} row(s), more than ROW_LIMIT={rule.row_limit} allows ({allowed})"
        for rule, acted, allowed in over_rules
    ]
    reasons = session.run(
        f"SELECT etl_column, etl_reason, COUNT(*) FROM {checked} WHERE etl_action = 'REJECT' "
        "GROUP BY etl_column, etl_reason ORDER BY COUNT(*) DESC, etl_column, etl_reason LIMIT 5",
        step="the most common reasons",
    ).all()
    common = "; ".join(f"{column} {reason} ({count} rows)" for column, reason, count in reasons)
    extra = f" Most common rejects: {common}." if common else ""
    return SqlGuardError(
        f"{session.action} {session.target}: load rule limit exceeded ({'; '.join(parts)}), "
        f"so {written}.{extra} Fix the source or SELECT, or raise ROW_LIMIT in "
        "config/load_rules.csv",
        load_rule_counts=counts,
    )


def _case(checks: list[_Check], part: int, text_type: str) -> str:
    """Return the first matching check's field, else NULL."""
    if not checks:
        return f"CAST(NULL AS {text_type})"
    whens = []
    for check in checks:
        raw = check[part]
        val = raw.value if hasattr(raw, "value") else str(raw)
        whens.append(f"WHEN {check[0]} THEN '{val.replace(chr(39), chr(39) * 2)}'")
    return f"CAST(CASE {' '.join(whens)} END AS {text_type})"


def _save(
    session: Session, checked: str, names: list[str], rejected: int, stamp: Mapping[str, object]
) -> str:
    """Replace this task run's rows in ``<target>__rejects`` with the ones just set aside."""
    rejects = f"{session.target}__rejects"
    text_type = session.dialect.string_type
    wanted = [(name, text_type) for name in names]
    wanted += [
        (
            column,
            "BIGINT" if column == "PIPELINE_RUN_ID" else session.dialect.audit_column_type(column),
        )
        for column in REJECT_AUDIT
    ]
    wanted += [("REJECT_REASON", text_type), ("REJECT_COLUMN", text_type)]
    present = {name.lower() for name, _ in session.columns(rejects)}
    if not present and not rejected:
        return rejects
    if not present:
        shape = ", ".join(f"CAST(NULL AS {kind}) AS {name}" for name, kind in wanted)
        session.create_side_table(
            rejects, f"SELECT {shape} FROM {checked} WHERE 1 = 0", step=f"create {rejects}"
        )
    for name, kind in wanted:
        if present and name.lower() not in present:
            session.run(
                f"ALTER TABLE {rejects} ADD COLUMN {name} {kind}",
                step=f"add column {name} to {rejects}",
            )
    session.run(
        f"DELETE FROM {rejects} WHERE TASK_RUN_ID = :task_run_id",
        {"task_run_id": session.task_run_id},
        step="clear this task run's earlier rejects",
    )
    if rejected:
        values = ", ".join(f"CAST({name} AS {text_type})" for name in names)
        session.run(
            f"INSERT INTO {rejects} ({', '.join(name for name, _ in wanted)}) SELECT {values}, "
            ":pipeline_run_id, :pipeline_id, :task_run_id, :now, :updated_by, etl_reason, "
            f"etl_column FROM {checked} WHERE etl_action = 'REJECT'",
            stamp,
            step=f"set the rows that do not fit aside in {rejects}",
        )
    return rejects
