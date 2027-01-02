"""Shared load-rule screening SQL builders, count collection, and scoped reject saving.

Used by both managed SQL actions (``handlers/sql/rejects.py``) and Python script landings
(``warehouse/landing.py``) so one implementation enforces every load rule identically.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.engine import Connection

from etl_craft.core.enums_load_rules import LIMIT_REQUIRED_ACTIONS, LoadAction, LoadProblem
from etl_craft.core.errors import SqlGuardError
from etl_craft.core.load_rules import ColumnKind, LoadRule, LoadRuleCount, resolve_rule
from etl_craft.core.time import as_utc
from etl_craft.dialects.warehouse.base import WarehouseDialect
from etl_craft.dialects.warehouse.load_rules import (
    ColumnPlan,
    ColumnPlanOptions,
    build_column_plan,
)
from etl_craft.dialects.warehouse.metadata import declared_type
from etl_craft.dialects.warehouse.protection import blanked
from etl_craft.dialects.warehouse.rule_rejects import REJECT_AUDIT

ScreenCheck = tuple[str, str, LoadProblem, LoadAction, str]
"""(sql_condition, column_name, problem, action, reason)."""

ScreenMod = tuple[str, str, LoadProblem, LoadAction, str]
"""(alias, column_name, problem, action, sql_condition) for TRIM / SET_NULL counters."""

TypedText = Callable[[str], str]
"""Gives a generated text expression the warehouse's text type."""

RunQuery = Callable[..., Any]
"""Callable executing ``(sql, params=None, *, step=...)`` against the active warehouse."""

EXAMPLES = 5
"""Reasons quoted in a refusal."""

FLAG_NONE = "0"
FLAG_DATE = "1"
FLAG_DATETIME = "2"
FLAG_FRACTIONAL_INT = "1"


@dataclass(frozen=True)
class ScreenShape:
    """Resolved target types, nullability, merge keys, and optional etl_flags text positions."""

    names: list[str]
    source_types: dict[str, str]
    target_types: dict[str, str]
    physical_types: dict[str, str]
    not_null: set[str]
    keys: list[str]
    flag_positions: Mapping[str, int] = field(default_factory=dict)
    kept_from: str | None = None
    """The target whose value ``PRESERVE_TARGET`` keeps where a NOT NULL column is NULL."""
    casts: Mapping[str, str] = field(default_factory=dict)
    """On a generic warehouse, each column's CAST to its type."""


@dataclass(frozen=True)
class RejectScope:
    """Optional landing ownership scope for ``<target>__rejects`` replacement."""

    landing_task_id: int | None = None
    item_key: str | None = None


@dataclass(frozen=True)
class RejectSaveRequest:
    """Parameters for saving rejected rows to ``<target>__rejects``."""

    dialect: WarehouseDialect
    target: str
    checked: str
    names: list[str]
    rejected: int
    stamp: Mapping[str, object]
    task_run_id: int
    existing_columns: set[str]
    run_query: RunQuery
    create_side_table: Callable[[str, str], None]
    scope: RejectScope | None = None
    clear: bool = True
    reason: str | None = None
    """Clear only this task run's rows with this reason, not all of them."""


def build_screening_sql(
    dialect: WarehouseDialect,
    conn: Connection,
    stage: str,
    rules: tuple[LoadRule, ...],
    shape: ScreenShape,
    *,
    dedupe_order: str | None = None,
) -> tuple[str, dict[str, ColumnPlan], list[ScreenMod]]:
    """Build the three-pass screening query (value checks, stored-value NULLs, duplicate keys)."""
    typed = dialect.typed_text
    pass1, plans, mods, bad_indices = _pass1_sql(dialect, conn, stage, rules, shape)
    p2_fail, p2_reject = _pass2_checks(rules, shape, bad_indices, dialect.string_type)
    body = _wrap_pass2(pass1, shape, mods, (p2_fail, p2_reject), typed)
    body = _pass3_dedupe(body, rules, shape, mods, typed, dedupe_order=dedupe_order)
    return body, plans, mods


def _pass1_sql(
    dialect: WarehouseDialect,
    conn: Connection,
    stage: str,
    rules: tuple[LoadRule, ...],
    shape: ScreenShape,
) -> tuple[str, dict[str, ColumnPlan], list[ScreenMod], set[int]]:
    named_empty_cols = {
        r.column_name.lower()
        for r in rules
        if r.problem == LoadProblem.EMPTY_TEXT and r.column_name is not None
    }
    p2_cols = shape.not_null | {k.lower() for k in shape.keys}
    plans: dict[str, ColumnPlan] = {}
    fail_checks: list[ScreenCheck] = []
    reject_checks: list[ScreenCheck] = []
    mods: list[ScreenMod] = []
    val_exprs: list[str] = []
    bad_selects: list[str] = []
    bad_indices: set[int] = set()
    flag_map = shape.flag_positions
    for i, name in enumerate(shape.names):
        low = name.lower()
        target_type = shape.target_types.get(low)
        source_type = shape.source_types.get(low)
        if target_type is None or source_type is None:
            val_exprs.append(f"s.{name} AS etl_val_{i}")
            continue
        plan = _column_plan(
            dialect,
            conn,
            name,
            (target_type, source_type, flag_map.get(low), shape.casts.get(low, "")),
            rules,
            named_empty_cols,
        )
        plans[low] = plan
        val_exprs.append(f"{_value_expression(plan, rules, name, mods)} AS etl_val_{i}")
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
    base_cols = [f"s.{n}" for n in shape.names] + val_exprs + mod_selects + bad_selects
    sql = _pass1_select(base_cols, ordered, shape, (mods, bad_indices), (stage, dialect.typed_text))
    return sql, plans, mods, bad_indices


def _pass1_select(
    base_cols: list[str],
    ordered: list[ScreenCheck],
    shape: ScreenShape,
    extras: tuple[list[ScreenMod], set[int]],
    ctx: tuple[str, TypedText],
) -> str:
    mods, bad_indices = extras
    stage, typed = ctx
    if not ordered:
        pass1_cols = [
            *base_cols,
            f"{typed('NULL')} AS etl_action",
            f"{typed('NULL')} AS etl_problem",
            f"{typed('NULL')} AS etl_column",
            f"{typed('NULL')} AS etl_reason",
        ]
        return f"SELECT {', '.join(pass1_cols)} FROM {stage} s"
    chunk_size = 20
    hit_cols: list[str] = []
    hit_names: list[str] = []
    for start in range(0, len(ordered), chunk_size):
        chunk = ordered[start : start + chunk_size]
        whens = " ".join(
            f"WHEN {entry[0]} THEN {start + offset + 1}" for offset, entry in enumerate(chunk)
        )
        alias = f"etl_h_{start // chunk_size}"
        hit_cols.append(f"CASE {whens} END AS {alias}")
        hit_names.append(f"p0.{alias}")
    inner = f"SELECT {', '.join(base_cols + hit_cols)} FROM {stage} s"
    hit_expr = hit_names[0] if len(hit_names) == 1 else f"COALESCE({', '.join(hit_names)})"
    outer_cols = (
        [f"p0.{n}" for n in shape.names]
        + [f"p0.etl_val_{i}" for i in range(len(shape.names))]
        + [f"p0.{alias}" for alias, _, _, _, _ in mods]
        + [f"p0.etl_bad_{i}" for i in sorted(bad_indices)]
        + [
            f"{_decode_hit(hit_expr, ordered, 3, typed)} AS etl_action",
            f"{_decode_hit(hit_expr, ordered, 2, typed)} AS etl_problem",
            f"{_decode_hit(hit_expr, ordered, 1, typed)} AS etl_column",
            f"{_decode_hit(hit_expr, ordered, 4, typed)} AS etl_reason",
        ]
    )
    return f"SELECT {', '.join(outer_cols)} FROM ({inner}) p0"


def _decode_hit(hit_expr: str, entries: list[ScreenCheck], field: int, typed: TypedText) -> str:
    whens = " ".join(
        f"WHEN {idx} THEN '{str(entry[field]).replace(chr(39), chr(39) * 2)}'"
        for idx, entry in enumerate(entries, start=1)
    )
    return typed(f"CASE {hit_expr} {whens} END")


def _column_plan(
    dialect: WarehouseDialect,
    conn: Connection,
    name: str,
    types: tuple[str, str, int | None, str],
    rules: tuple[LoadRule, ...],
    named_empty_cols: set[str],
) -> ColumnPlan:
    target_type, source_type, flag_pos, standard_cast = types
    date_rule = resolve_rule(rules, name, LoadProblem.BAD_DATE)
    vc_rule = resolve_rule(rules, name, LoadProblem.VALUE_CHANGES)
    opts = ColumnPlanOptions(
        named_empty_text=name.lower() in named_empty_cols,
        date_format=date_rule.date_format,
        time_zone=date_rule.time_zone,
        check_value_changes=vc_rule.action != LoadAction.LOAD,
        standard_cast=standard_cast,
    )
    plan = build_column_plan(dialect, f"s.{name}", target_type, source_type, opts, conn=conn)
    if flag_pos is None:
        return plan
    flag_expr = f"SUBSTRING(s.etl_flags, {flag_pos}, 1)"
    return _adapt_for_python_flags(f"s.{name}", flag_expr, plan, opts)


def _adapt_for_python_flags(
    col: str,
    flag_expr: str,
    plan: ColumnPlan,
    opts: ColumnPlanOptions,
) -> ColumnPlan:
    """Handle mixed native Python date/datetime and fractional numbers alongside text values."""
    kind = plan.target_info.kind
    if kind in {ColumnKind.DATE, ColumnKind.TIMESTAMP}:
        return _adapt_native_temporal(col, flag_expr, plan, opts)
    if kind == ColumnKind.INTEGER:
        return _adapt_native_fractional_int(col, flag_expr, plan, opts)
    return plan


def _adapt_native_temporal(
    col: str,
    flag_expr: str,
    plan: ColumnPlan,
    opts: ColumnPlanOptions,
) -> ColumnPlan:
    """Native Python date/datetime values bypass DATE_FORMAT even when other rows hold text."""
    target_sql = plan.target_info.raw
    native_guard = f"({flag_expr} IN ('{FLAG_DATE}', '{FLAG_DATETIME}'))"
    not_native = f"({flag_expr} NOT IN ('{FLAG_DATE}', '{FLAG_DATETIME}'))"
    problems = dict(plan.problem_conditions)
    for prob in (LoadProblem.BAD_DATE, LoadProblem.EMPTY_TEXT):
        if prob in problems:
            cond, reason = problems[prob]
            problems[prob] = (f"({not_native} AND {cond})", reason)
    if plan.target_info.kind == ColumnKind.DATE:
        native_expr = f"CAST(SUBSTRING({col}, 1, 10) AS DATE)"
        if opts.check_value_changes:
            dt_has_time = (
                f"({col} IS NOT NULL AND {flag_expr} = '{FLAG_DATETIME}' "
                f"AND SUBSTRING({col}, 12, 8) <> '00:00:00')"
            )
            if LoadProblem.VALUE_CHANGES in problems:
                old_cond, old_reason = problems[LoadProblem.VALUE_CHANGES]
                problems[LoadProblem.VALUE_CHANGES] = (
                    f"(({not_native} AND {old_cond}) OR {dt_has_time})",
                    old_reason,
                )
            else:
                problems[LoadProblem.VALUE_CHANGES] = (
                    dt_has_time,
                    f"VALUE_CHANGES: time part dropped for {target_sql}",
                )
    else:
        native_expr = f"CAST({col} AS {plan.target_info.stored})"
    valid_expr = f"CASE WHEN {native_guard} THEN {native_expr} ELSE {plan.valid_expr} END"
    return ColumnPlan(
        plan.column, plan.target_info, plan.source_info, problems, valid_expr, plan.trimmed_expr
    )


def _adapt_native_fractional_int(
    col: str,
    flag_expr: str,
    plan: ColumnPlan,
    opts: ColumnPlanOptions,
) -> ColumnPlan:
    """Native float/Decimal with fractional digits into INTEGER is VALUE_CHANGES, not BAD_NUMBER.

    Python sets FLAG_FRACTIONAL_INT only when the exact half-away-from-zero rounded integer fits
    the target type's bounds; out-of-range fractional numbers leave the flag unset so BAD_NUMBER
    classifies them without any floating-point conversion or database overflow.
    """
    target_sql = plan.target_info.raw
    is_frac = f"({flag_expr} = '{FLAG_FRACTIONAL_INT}')"
    not_frac = f"({flag_expr} <> '{FLAG_FRACTIONAL_INT}')"
    frac_ok = f"({col} IS NOT NULL AND {is_frac})"
    problems = dict(plan.problem_conditions)
    if LoadProblem.BAD_NUMBER in problems:
        old_cond, old_reason = problems[LoadProblem.BAD_NUMBER]
        problems[LoadProblem.BAD_NUMBER] = (f"({not_frac} AND {old_cond})", old_reason)
    if opts.check_value_changes:
        if LoadProblem.VALUE_CHANGES in problems:
            old_cond, old_reason = problems[LoadProblem.VALUE_CHANGES]
            problems[LoadProblem.VALUE_CHANGES] = (
                f"(({not_frac} AND {old_cond}) OR {frac_ok})",
                old_reason,
            )
        else:
            problems[LoadProblem.VALUE_CHANGES] = (
                frac_ok,
                f"VALUE_CHANGES: fractional part rounded for {target_sql}",
            )
    dot = f"POSITION('.' IN {col})"
    int_part = f"CAST(SUBSTRING({col}, 1, {dot} - 1) AS BIGINT)"
    round_step = (
        f"(CASE WHEN SUBSTRING({col}, {dot} + 1, 1) >= '5' "
        f"THEN CASE WHEN SUBSTRING({col}, 1, 1) = '-' THEN -1 ELSE 1 END ELSE 0 END)"
    )
    frac_cast = f"CAST({int_part} + {round_step} AS {plan.target_info.stored})"
    valid_expr = f"CASE WHEN {is_frac} THEN {frac_cast} ELSE {plan.valid_expr} END"
    return ColumnPlan(
        plan.column, plan.target_info, plan.source_info, problems, valid_expr, plan.trimmed_expr
    )


def _pass2_checks(
    rules: tuple[LoadRule, ...], shape: ScreenShape, bad_indices: set[int], text_type: str
) -> tuple[list[ScreenCheck], list[ScreenCheck]]:
    name_to_idx = {n.lower(): i for i, n in enumerate(shape.names)}
    p2_fail: list[ScreenCheck] = []
    p2_reject: list[ScreenCheck] = []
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
            if shape.kept_from is not None and low in shape.physical_types:
                # A generic warehouse refuses a cleared NOT NULL column before its merge.
                blank = "blank_columns" in name_to_idx and not shape.casts
                cleared = f" OR {blanked(name, text_type, 'p1')}" if blank else ""
                cond = f"({cond} AND (t.{name} IS NULL{cleared}))"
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
    body: str,
    rules: tuple[LoadRule, ...],
    shape: ScreenShape,
    mods: list[ScreenMod],
    typed: TypedText,
    *,
    dedupe_order: str | None = None,
) -> str:
    if not shape.keys or dedupe_order is not None:
        return body
    dup_eff = resolve_rule(rules, shape.keys[0], LoadProblem.DUPLICATE_KEY)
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

    def pick(found: str, column: str) -> str:
        return typed(f"CASE WHEN {twice} THEN '{found}' ELSE {column} END") + f" AS {column}"

    return (
        f"SELECT {', '.join(passthrough)}, "
        f"{pick(act_lit, 'etl_action')}, "
        f"{pick(LoadProblem.DUPLICATE_KEY.value, 'etl_problem')}, "
        f"{pick(key_label, 'etl_column')}, "
        f"{pick('DUPLICATE_KEY: MERGE_KEY returned more than once', 'etl_reason')} "
        f"FROM ({body}) p3"
    )


def _value_expression(
    plan: ColumnPlan, rules: tuple[LoadRule, ...], name: str, mods: list[ScreenMod]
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
    shape: ScreenShape,
    mods: list[ScreenMod],
    checks: tuple[list[ScreenCheck], list[ScreenCheck]],
    typed: TypedText,
) -> str:
    """Merge pass-2 NULL checks with pass-1 outcomes preserving FAIL > REJECT precedence."""
    names = shape.names
    p2_fail, p2_reject = checks
    if not p2_fail and not p2_reject:
        return pass1
    kept = ""
    if shape.kept_from is not None:
        position = {name.lower(): i for i, name in enumerate(names)}
        match = " AND ".join(f"t.{k} = p1.etl_val_{position[k.lower()]}" for k in shape.keys)
        kept = f" LEFT JOIN {shape.kept_from} t ON {match}"
    passthrough = (
        [f"p1.{n}" for n in names]
        + [f"p1.etl_val_{i}" for i in range(len(names))]
        + [f"p1.{alias}" for alias, _, _, _, _ in mods]
    )

    def _pick(part_idx: int, p1_col: str) -> str:
        branches = [f"WHEN p1.etl_action = 'FAIL' THEN p1.{p1_col}"]
        for chk in p2_fail:
            val = str(chk[part_idx])
            branches.append(f"WHEN {chk[0]} THEN '{val.replace(chr(39), chr(39) * 2)}'")
        branches.append(f"WHEN p1.etl_action = 'REJECT' THEN p1.{p1_col}")
        for chk in p2_reject:
            val = str(chk[part_idx])
            branches.append(f"WHEN {chk[0]} THEN '{val.replace(chr(39), chr(39) * 2)}'")
        return typed(f"CASE {' '.join(branches)} END")

    return (
        f"SELECT {', '.join(passthrough)}, "
        f"{_pick(3, 'etl_action')} AS etl_action, "
        f"{_pick(2, 'etl_problem')} AS etl_problem, "
        f"{_pick(1, 'etl_column')} AS etl_column, "
        f"{_pick(4, 'etl_reason')} AS etl_reason "
        f"FROM ({pass1}) p1{kept}"
    )


def collect_counts(
    run_query: RunQuery, checked: str, mods: list[ScreenMod]
) -> tuple[LoadRuleCount, ...]:
    """Query per-(column, problem, action) row counts from the checked scratch table."""
    counts: list[LoadRuleCount] = []
    rows = run_query(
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
        row = run_query(
            f"SELECT {sums} FROM {checked}",
            step="count rows modified by TRIM and SET_NULL rules",
        ).one()
        for idx, (_, col, prob, act, _) in enumerate(mods):
            n = int(row[idx])
            if n > 0:
                counts.append(LoadRuleCount(col, prob, act, n))
    return tuple(counts)


def exceeded_limits(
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


def fail_error(
    run_query: RunQuery,
    dialect: WarehouseDialect,
    label: str,
    checked: str,
    counts: tuple[LoadRuleCount, ...],
    source: int,
) -> SqlGuardError:
    """Return a refusal naming the failing column, problem, sample offending value, and remedy."""
    samples = run_query(
        f"SELECT etl_column, etl_problem, etl_reason, COUNT(*) FROM {checked} "
        "WHERE etl_action = 'FAIL' "
        "GROUP BY etl_column, etl_problem, etl_reason "
        f"ORDER BY COUNT(*) DESC, etl_column, etl_problem{dialect.limit(EXAMPLES)}",
        step="most common failing load problems",
    ).fetchmany(EXAMPLES)
    first_col = str(samples[0][0]) if samples else ""
    sample_val = ""
    if first_col and "," not in first_col:
        value = dialect.as_text(first_col)
        # Without a LIMIT, an aggregate keeps the driver from fetching every failing value.
        value = f"MIN({value})" if dialect.standard_sql else value
        found = run_query(
            f"SELECT {value} FROM {checked} "
            f"WHERE etl_action = 'FAIL' AND etl_column = :col{dialect.limit(1)}",
            {"col": first_col},
            step="sample offending value",
        ).scalar()
        if found is not None:
            sample_val = f" (sample value: {str(found)[:80]!r})"
    return failed_checks(label, counts, source, sample_val, [(c, r, n) for c, _, r, n in samples])


def failed_checks(
    label: str,
    counts: tuple[LoadRuleCount, ...],
    source: int,
    sample_val: str,
    common: Sequence[tuple[str, str, int]],
) -> SqlGuardError:
    """Word the refusal of rows that failed: ``common`` has columns, reasons and row counts."""
    summary = "; ".join(f"{col} {reason} ({n} rows)" for col, reason, n in common)
    total_fail = sum(c.row_count for c in counts if c.action == LoadAction.FAIL)
    return SqlGuardError(
        f"{label}: {total_fail} of {source} row(s) failed load checks"
        f"{sample_val}: {summary}. Fix the source or SELECT, or add a rule in "
        "config/load_rules.csv",
        load_rule_counts=counts,
    )


def over_limit_error(
    run_query: RunQuery,
    dialect: WarehouseDialect,
    label: str,
    checked: str,
    over_rules: list[tuple[LoadRule, int, int]],
    outcome: tuple[int, tuple[LoadRuleCount, ...], str],
) -> SqlGuardError:
    """Return the error for one or more load rules exceeding their ``ROW_LIMIT``."""
    reasons = run_query(
        f"SELECT etl_column, etl_reason, COUNT(*) FROM {checked} WHERE etl_action = 'REJECT' "
        "GROUP BY etl_column, etl_reason ORDER BY COUNT(*) DESC, etl_column, etl_reason"
        f"{dialect.limit(EXAMPLES)}",
        step="the most common reasons",
    ).fetchmany(EXAMPLES)
    return over_limit(label, over_rules, outcome, [(c, r, n) for c, r, n in reasons])


def over_limit(
    label: str,
    over_rules: list[tuple[LoadRule, int, int]],
    outcome: tuple[int, tuple[LoadRuleCount, ...], str],
    common: Sequence[tuple[str, str, int]],
) -> SqlGuardError:
    """Word the refusal of too many rows: ``common`` has columns, reasons and row counts."""
    source, counts, written = outcome
    parts = [
        f"{rule.column_name or 'all columns'} {rule.problem.value}/{rule.action.value}: "
        f"{acted} of {source} row(s), more than ROW_LIMIT={rule.row_limit} allows ({allowed})"
        for rule, acted, allowed in over_rules
    ]
    listed = "; ".join(f"{column} {reason} ({count} rows)" for column, reason, count in common)
    extra = f" Most common rejects: {listed}." if listed else ""
    return SqlGuardError(
        f"{label}: load rule limit exceeded ({'; '.join(parts)}), "
        f"so {written}.{extra} Fix the source or SELECT, or raise ROW_LIMIT in "
        "config/load_rules.csv",
        load_rule_counts=counts,
    )


def plain_utc(moment: object) -> datetime:
    """Return a time as UTC without an offset: drivers disagree on what to do with one."""
    assert isinstance(moment, datetime)
    return as_utc(moment).astimezone(UTC).replace(tzinfo=None)


def save_rejects(req: RejectSaveRequest) -> str:
    """Replace this task run's or landing item's rows in ``<target>__rejects``."""
    dialect = req.dialect
    rejects = dialect.relation(f"{req.target}__rejects")
    text_type = dialect.text_storage()
    wanted: list[tuple[str, str]] = [(name, text_type) for name in req.names]
    wanted += [
        (
            column,
            "BIGINT" if column == "EC_PIPELINE_RUN_ID" else dialect.audit_column_type(column),
        )
        for column in REJECT_AUDIT
    ]
    # Unlimited text cannot be compared or grouped everywhere; these two are short.
    short = "VARCHAR(1000)" if dialect.standard_sql else text_type
    wanted += [("EC_REJECT_REASON", short), ("EC_REJECT_COLUMN", short)]
    is_landing = req.scope is not None and req.scope.landing_task_id is not None
    if is_landing:
        wanted += [("EC_LANDING_TASK_ID", "BIGINT"), ("EC_ITEM_KEY", "VARCHAR(512)")]
    if not req.existing_columns and not req.rejected:
        return rejects
    if not req.existing_columns and dialect.standard_sql:
        declared = ", ".join(f"{name} {kind}" for name, kind in wanted)
        req.run_query(f"CREATE TABLE {rejects} ({declared})", step=f"create {rejects}")
    elif not req.existing_columns:
        shape_sql = ", ".join(
            f"CAST(NULL AS {declared_type(dialect, kind) or kind}) AS {name}"
            for name, kind in wanted
        )
        req.create_side_table(rejects, f"SELECT {shape_sql} FROM {req.checked} WHERE 1 = 0")
    for name, kind in wanted:
        if req.existing_columns and name.strip('"`').lower() not in req.existing_columns:
            req.run_query(
                # The side table is never in the target's own storage format.
                dialect.add_column_sql(
                    rejects, name, dialect.evolution_column_type(kind), target=False
                ),
                step=f"add column {name} to {rejects}",
            )
    if is_landing and req.scope is not None:
        where = "EC_LANDING_TASK_ID = :landing_owner"
        del_params: dict[str, object] = {"landing_owner": req.scope.landing_task_id}
        if req.scope.item_key is not None:
            where += " AND EC_ITEM_KEY = :landing_item"
            del_params["landing_item"] = req.scope.item_key
        req.run_query(
            f"DELETE FROM {rejects} WHERE {where}",
            del_params,
            step="clear this landing scope's earlier rejects",
        )
    elif req.clear:
        only = {} if req.reason is None else {"reject_reason": req.reason}
        req.run_query(
            f"DELETE FROM {rejects} WHERE EC_TASK_RUN_ID = :task_run_id"
            + (" AND EC_REJECT_REASON = :reject_reason" if only else ""),
            {"task_run_id": req.task_run_id, **only},
            step="clear this task run's earlier rejects",
        )
    if req.rejected:
        values = ", ".join(dialect.as_text(name) for name in req.names)
        extra_vals = ""
        insert_params = dict(req.stamp)
        if dialect.standard_sql:
            insert_params["now"] = plain_utc(req.stamp["now"])
        if is_landing and req.scope is not None:
            extra_vals = ", :landing_owner, :landing_item"
            insert_params["landing_owner"] = req.scope.landing_task_id
            insert_params["landing_item"] = req.scope.item_key
        req.run_query(
            f"INSERT INTO {rejects} ({', '.join(name for name, _ in wanted)}) SELECT {values}, "
            ":pipeline_run_id, :pipeline_id, :task_run_id, :now, :updated_by, etl_reason, "
            f"etl_column{extra_vals} FROM {req.checked} WHERE etl_action = 'REJECT'",
            insert_params,
            step=f"set the rows that do not fit aside in {rejects}",
        )
    return rejects
