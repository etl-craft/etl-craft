"""Validate ``CFG_LOAD_RULES`` against each task's target contract, keys, and SQL action."""

from __future__ import annotations

from collections.abc import Mapping

from sqlalchemy.engine import Connection

from etl_craft.core.date_formats import parse_date_format, validate_time_zone
from etl_craft.core.enums import Handler, SqlAction
from etl_craft.core.enums_load_rules import (
    ALLOWED_ACTIONS,
    LIMIT_REQUIRED_ACTIONS,
    SCREENED,
    LoadAction,
    LoadProblem,
)
from etl_craft.core.errors import MetadataError
from etl_craft.core.load_rules import (
    LoadRule,
    applicable_problems,
    classify_type,
    composite_duplicate_key_problem,
    reject_limit_migration_message,
)
from etl_craft.core.text import is_safe_identifier
from etl_craft.engine.repository.load_rules import fetch_load_rules
from etl_craft.engine.repository.source_columns import SourceColumn, fetch_source_columns
from etl_craft.engine.repository.validation import ActiveTask
from etl_craft.handlers.parameters import parameter_problems
from etl_craft.handlers.sql.spec import MERGES, read_action


def check_task_load_rules(
    conn: Connection, task: ActiveTask, params: Mapping[str, str]
) -> list[str]:
    """Validate load rules and task parameters without duplicating retired REJECT_LIMIT refusals."""
    without_retired = {k: v for k, v in params.items() if k != "REJECT_LIMIT"}
    return task_load_rule_problems(
        conn,
        pipeline_code=task.pipeline_code,
        task_id=task.task_id,
        task_code=task.task_code,
        handler=task.handler,
        params=params,
    ) + parameter_problems(task.handler, without_retired)


def task_load_rule_problems(
    conn: Connection,
    *,
    pipeline_code: str,
    task_id: int,
    task_code: str,
    handler: str,
    params: Mapping[str, str],
) -> list[str]:
    """Return every load-rule problem for one task, naming task, column, value, expected, remedy."""
    problems: list[str] = []
    raw_action = (params.get("SQL_ACTION") or "").strip().upper()
    is_merge = raw_action in {a.value for a in MERGES}
    if "REJECT_LIMIT" in params:
        problems.append(
            reject_limit_migration_message(
                pipeline_code, task_code, params["REJECT_LIMIT"], is_merge=is_merge
            )
        )
    rules = fetch_load_rules(conn, task_id)
    if not rules:
        return problems
    label = f"{pipeline_code}.{task_code}"
    if handler == Handler.PYTHON:
        return problems + _python_load_rule_problems(conn, label, rules, params)
    if handler != Handler.SQL:
        problems.append(
            f"{label}: load_rules.csv has {len(rules)} rule(s) on TASK_TYPE={handler}; "
            "expected a managed SQL writer task or a Python landing task with a declared target "
            "and columns; remove the rules or move them to a writer task"
        )
        return problems
    action = read_action(params)
    if action not in SCREENED:
        allowed = ", ".join(sorted(a.value for a in SCREENED))
        problems.append(
            f"{label}: load_rules.csv has {len(rules)} rule(s) on SQL_ACTION={action}; "
            f"expected one of {allowed}; remove the rules from this task"
        )
        return problems
    merge_key_list = (
        [part.strip() for part in (params.get("MERGE_KEY") or "").split("|") if part.strip()]
        if action in MERGES
        else []
    )
    merge_keys = {part.lower() for part in merge_key_list}
    contract_cols = _contract_columns(conn, params.get("TARGET_OBJECT"))
    for rule in rules:
        if comp_prob := composite_duplicate_key_problem(
            label, rule.column_name, rule.problem, merge_key_list
        ):
            problems.append(comp_prob)
        problems.extend(_rule_problems(label, rule, action, merge_keys, contract_cols))
    return problems


def _contract_columns(conn: Connection, raw_target: str | None) -> dict[str, SourceColumn]:
    target_obj = (raw_target or "").strip().lower()
    if not target_obj:
        return {}
    target_tail = ".".join(target_obj.split(".")[-2:])
    contract_cols: dict[str, SourceColumn] = {}
    for col in fetch_source_columns(conn):
        tname = col.table_name.lower()
        if tname == target_obj or (target_tail and ".".join(tname.split(".")[-2:]) == target_tail):
            contract_cols[col.column_name.lower()] = col
    return contract_cols


def _python_load_rule_problems(
    conn: Connection,
    label: str,
    rules: tuple[LoadRule, ...],
    params: Mapping[str, str],
) -> list[str]:
    target_obj = (params.get("TARGET_OBJECT") or "").strip()
    if not target_obj:
        return [
            f"{label}: load_rules.csv has {len(rules)} rule(s) on TASK_TYPE=PYTHON with no "
            "declared landing target; expected TARGET_SCHEMA_NAME and TARGET_TABLE_NAME in "
            "tasks.csv with columns in columns.csv; declare the landing target or remove the rules"
        ]
    contract_cols = _contract_columns(conn, target_obj)
    if not contract_cols:
        return [
            f"{label}: load_rules.csv has {len(rules)} rule(s) on TASK_TYPE=PYTHON target "
            f"{target_obj!r} with no declared columns in columns.csv; declare the landing "
            "table's columns in config/columns.csv or remove the rules"
        ]
    issues: list[str] = []
    for rule in rules:
        issues.extend(_rule_problems(label, rule, None, set(), contract_cols))
    return issues


def _rule_problems(
    task_label: str,
    rule: LoadRule,
    sql_action: SqlAction | None,
    merge_keys: set[str],
    contract_cols: Mapping[str, SourceColumn],
) -> list[str]:
    issues: list[str] = []
    col = rule.column_name
    where = f"{task_label} ({col or 'all columns'}, {rule.problem.value})"
    if col is not None and not is_safe_identifier(col):
        issues.append(
            f"{where}: COLUMN_NAME={col!r}; expected an unquoted SQL identifier; "
            "correct COLUMN_NAME in load_rules.csv"
        )
    if rule.action not in ALLOWED_ACTIONS[rule.problem]:
        choices = ", ".join(sorted(a.value for a in ALLOWED_ACTIONS[rule.problem]))
        issues.append(
            f"{where}: ACTION={rule.action.value!r} is not offered by {rule.problem.value}; "
            f"expected one of {choices}; correct ACTION in load_rules.csv"
        )
    if rule.action in LIMIT_REQUIRED_ACTIONS and rule.row_limit is None:
        issues.append(
            f"{where}: ROW_LIMIT is empty for ACTION={rule.action.value}; expected a row count "
            "or percentage (such as 100 or 5%, or 100% for all); set ROW_LIMIT in load_rules.csv"
        )
    if rule.action not in LIMIT_REQUIRED_ACTIONS and rule.row_limit is not None:
        issues.append(
            f"{where}: ROW_LIMIT={rule.row_limit} is set for ACTION={rule.action.value}; "
            "expected empty ROW_LIMIT for FAIL and LOAD; clear ROW_LIMIT in load_rules.csv"
        )
    if rule.problem != LoadProblem.BAD_DATE and (rule.date_format or rule.time_zone):
        issues.append(
            f"{where}: DATE_FORMAT/TIMEZONE set on PROBLEM={rule.problem.value}; "
            "expected them only with PROBLEM=BAD_DATE; clear them in load_rules.csv"
        )
    if rule.date_format is not None:
        try:
            parse_date_format(rule.date_format, where)
        except MetadataError as error:
            issues.append(str(error))
    if rule.time_zone is not None:
        try:
            validate_time_zone(rule.time_zone, where)
        except MetadataError as error:
            issues.append(str(error))
    if rule.problem in {LoadProblem.NULL_KEY, LoadProblem.DUPLICATE_KEY} and (
        sql_action is None or sql_action not in MERGES
    ):
        kind_desc = (
            "Python landing tasks (no merge key)"
            if sql_action is None
            else f"SQL_ACTION={sql_action}"
        )
        issues.append(
            f"{where}: PROBLEM={rule.problem.value} applies only to merge tasks, not "
            f"{kind_desc}; remove this rule from load_rules.csv"
        )
    if col is not None:
        issues.extend(_column_rule_problems(where, col, rule, merge_keys, contract_cols))
    return issues


def _column_rule_problems(
    where: str,
    col: str,
    rule: LoadRule,
    merge_keys: set[str],
    contract_cols: Mapping[str, SourceColumn],
) -> list[str]:
    issues: list[str] = []
    col_lower = col.lower()
    if col_lower in merge_keys and rule.action in {LoadAction.TRIM, LoadAction.SET_NULL}:
        issues.append(
            f"{where}: ACTION={rule.action.value} is forbidden on MERGE_KEY column {col!r}; "
            "expected FAIL or REJECT; change ACTION in load_rules.csv"
        )
    if not contract_cols:
        return issues
    spec = contract_cols.get(col_lower)
    if spec is None:
        known = ", ".join(sorted(contract_cols))
        issues.append(
            f"{where}: COLUMN_NAME={col!r} is not in the target table's columns.csv "
            f"({known}); correct COLUMN_NAME in load_rules.csv"
        )
        return issues
    info = classify_type(spec.data_type)
    if rule.problem not in applicable_problems(info, named_column=True):
        issues.append(
            f"{where}: PROBLEM={rule.problem.value} cannot occur on column {col!r} "
            f"with DATA_TYPE={spec.data_type!r}; remove this rule or choose an applicable "
            "problem in load_rules.csv"
        )
    if spec.is_nullable == "N" and rule.action == LoadAction.SET_NULL:
        issues.append(
            f"{where}: ACTION=SET_NULL is forbidden on NOT NULL column {col!r}; "
            "expected FAIL or REJECT; change ACTION in load_rules.csv"
        )
    return issues
