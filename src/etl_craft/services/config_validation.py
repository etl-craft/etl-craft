"""Config-row validation shared by file loading and Engine DB application."""

import json
import re
from collections.abc import Callable, Container
from datetime import date
from decimal import Decimal, InvalidOperation

from etl_craft.core.business_rules import rule_shape_problem
from etl_craft.core.conditions import Scope, parse
from etl_craft.core.date_formats import parse_date_format, validate_time_zone
from etl_craft.core.enums_load_rules import (
    ALLOWED_ACTIONS,
    LIMIT_REQUIRED_ACTIONS,
    LoadAction,
    LoadProblem,
)
from etl_craft.core.errors import ConditionError, MetadataError, MetadataFileError
from etl_craft.core.load_rules import parse_row_limit, reject_limit_migration_message
from etl_craft.core.restart import parse_auto_restart
from etl_craft.core.text import is_metadata_code, is_safe_identifier
from etl_craft.engine.repository.config_rows import (
    BUSINESS_RULES,
    LOAD_RULES,
    OBJECT_TABLES,
    PIPELINES,
    SOURCE_COLUMNS,
    TASK_PARAMETERS,
    TASKS,
    Column,
    ConfigTable,
    Value,
)


def row_problem(
    table: ConfigTable, values: dict[str, Value], provided: Container[str] | None = None
) -> str | None:
    """Return the remedy for an invalid row, before writing any config rows."""
    if table is OBJECT_TABLES:
        return _table_problem(values)
    if table in (SOURCE_COLUMNS, BUSINESS_RULES, TASKS) and (
        problem := _identifier_problem(table, values)
    ):
        return problem
    if (
        table is TASK_PARAMETERS
        and str(values["PARAMETER_NAME"]).strip().upper() == "TARGET_OBJECT"
    ):
        return (
            "TARGET_OBJECT is derived; set TARGET_CATALOG_NAME, TARGET_SCHEMA_NAME and"
            " TARGET_TABLE_NAME in tasks.csv"
        )
    if (
        table is TASK_PARAMETERS
        and provided is None
        and str(values["PARAMETER_NAME"]).strip().upper() == "REJECT_LIMIT"
    ):
        return reject_limit_migration_message(
            str(values["PIPELINE_CODE"]),
            str(values["TASK_CODE"]),
            str(values.get("PARAMETER_VALUE") or ""),
        )
    if table is LOAD_RULES:
        return _load_rule_problem(values)
    if table is BUSINESS_RULES and provided is None:
        return rule_shape_problem(
            str(values["BUSINESS_RULE_LEVEL"]),
            None
            if values["BUSINESS_RULE_KEY_COLUMN"] is None
            else str(values["BUSINESS_RULE_KEY_COLUMN"]),
            str(values["BUSINESS_RULE_TYPE"]),
        )
    if table is TASKS:
        schema, target = values["TARGET_SCHEMA_NAME"], values["TARGET_TABLE_NAME"]
        targets_given = provided is None or all(
            key in provided
            for key in ("TARGET_CATALOG_NAME", "TARGET_SCHEMA_NAME", "TARGET_TABLE_NAME")
        )
        if targets_given and (
            (schema is None) != (target is None)
            or (schema is None and values["TARGET_CATALOG_NAME"] is not None)
        ):
            return (
                "a target needs both TARGET_SCHEMA_NAME and TARGET_TABLE_NAME; leave "
                "all target components empty for a task without one"
            )
    if table in (PIPELINES, TASKS):
        scope = Scope.PIPELINE if table is PIPELINES else Scope.TASK
        column = "START_CONDITION" if table is PIPELINES else "RUN_CONDITION"
        condition = values[column]
        if condition is not None and (provided is None or column in provided):
            try:
                parse(str(condition), scope)
            except ConditionError as error:
                return f"column {column}: {table.label(values)} {error}; correct the condition"
    return None


def _load_rule_problem(values: dict[str, Value]) -> str | None:
    col = values.get("COLUMN_NAME")
    if col is not None and not is_safe_identifier(str(col)):
        return f"COLUMN_NAME={str(col)!r}: expected an unquoted SQL identifier"
    problem = LoadProblem(str(values["PROBLEM"]))
    action = LoadAction(str(values["ACTION"]))
    where = f"{values['PIPELINE_CODE']}.{values['TASK_CODE']} ({col or 'all columns'}, {problem})"
    if action not in ALLOWED_ACTIONS[problem]:
        choices = ", ".join(sorted(a.value for a in ALLOWED_ACTIONS[problem]))
        return (
            f"{where}: ACTION={action.value!r} is not allowed for PROBLEM={problem.value}; "
            f"expected one of {choices}; correct ACTION in load_rules.csv"
        )
    raw_limit = values.get("ROW_LIMIT")
    if action in LIMIT_REQUIRED_ACTIONS and raw_limit is None:
        return (
            f"{where}: ROW_LIMIT is required for ACTION={action.value}; expected a row count "
            "or percentage (such as 100 or 5%, or 100% for all); set ROW_LIMIT in load_rules.csv"
        )
    if action not in LIMIT_REQUIRED_ACTIONS and raw_limit is not None:
        return (
            f"{where}: ROW_LIMIT={raw_limit!r} is not allowed for ACTION={action.value}; "
            "expected empty ROW_LIMIT for FAIL and LOAD; clear ROW_LIMIT in load_rules.csv"
        )
    if raw_limit is not None:
        try:
            parse_row_limit(str(raw_limit), where)
        except MetadataError as error:
            return str(error)
    fmt = values.get("DATE_FORMAT")
    tz = values.get("TIME_ZONE")
    if problem != LoadProblem.BAD_DATE and (fmt is not None or tz is not None):
        return (
            f"{where}: DATE_FORMAT and TIME_ZONE apply only to PROBLEM=BAD_DATE; "
            "clear them in load_rules.csv"
        )
    if fmt is not None:
        try:
            parse_date_format(str(fmt), where)
        except MetadataError as error:
            return str(error)
    if tz is not None:
        try:
            validate_time_zone(str(tz), where)
        except MetadataError as error:
            return str(error)
    return None


def _table_problem(values: dict[str, Value]) -> str | None:
    for name in ("REJECT_RETENTION_DAYS", "SNAPSHOT_RETENTION_DAYS", "ORPHAN_RETENTION_DAYS"):
        days = values.get(name)
        if days is not None and (int(str(days)) > 36500 or values.get("OBJECT_KIND") == "VIEW"):
            return f"{name}={days!r}: expected at most 36500 days on a TABLE; correct tables.csv"
    return _identifier_problem(OBJECT_TABLES, values)


def _identifier_problem(table: ConfigTable, values: dict[str, Value]) -> str | None:
    names = (
        ("TARGET_CATALOG_NAME", "TARGET_SCHEMA_NAME", "TARGET_TABLE_NAME")
        if table is TASKS
        else ("CATALOG_NAME", "SCHEMA_NAME", "TABLE_NAME", "COLUMN_NAME")
    )
    for name in names:
        value = values.get(name)
        if value is not None and not is_safe_identifier(str(value)):
            return f"{name}={str(value)!r}: expected a separate unquoted SQL identifier"
    return None


_TEXT_PARSERS: dict[str, Callable[[str], Value]] = {}
"""The columns whose text is read by one function; filled below, after the functions exist."""


def parse_cell(column: Column, cell: str) -> Value:
    """Return a cell's value in its column's type; ``MetadataFileError`` says what was expected."""
    if cell == "":
        if column.required:
            raise MetadataFileError("is empty; this column needs a value")
        return column.default
    if column.kind == "code":
        if not is_metadata_code(cell):
            raise MetadataFileError(
                f"{cell!r} is not a code: start with an ASCII letter, then use letters, digits "
                "or _, at most 128 characters"
            )
        return cell
    if column.kind == "choice":
        if cell not in column.choices:
            raise MetadataFileError(f"{cell!r} is not one of {', '.join(column.choices)}")
        return cell
    if column.kind == "int":
        if not re.fullmatch(r"-?[0-9]+", cell):
            raise MetadataFileError(f"{cell!r} is not a whole number")
        number = int(cell)
        if column.minimum is not None and number < column.minimum:
            raise MetadataFileError(f"{number} is less than {column.minimum}")
        return number
    parser = _TEXT_PARSERS.get(column.kind)
    return cell if parser is None else parser(cell)


def parse_decimal(cell: str) -> float:
    """Read a finite numeric config cell."""
    try:
        decimal = Decimal(cell)
    except InvalidOperation:
        raise MetadataFileError(f"{cell!r} is not a number") from None
    if not decimal.is_finite():
        raise MetadataFileError(f"{cell!r} is not a finite number")
    return float(decimal)


def parse_date(cell: str) -> date:
    """Read a date with the config file's exact ISO representation."""
    try:
        if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", cell):
            return date.fromisoformat(cell)
    except ValueError:
        pass
    raise MetadataFileError(f"{cell!r} is not a date written YYYY-MM-DD")


def parse_object(cell: str) -> dict[str, object]:
    """Read a JSON object rather than another JSON value."""
    try:
        parsed = json.loads(cell)
    except ValueError as error:
        raise MetadataFileError(f"is not JSON: {error}") from None
    if not isinstance(parsed, dict):
        raise MetadataFileError("is not a JSON object; write it as {...}")
    return parsed


_TEXT_PARSERS.update(
    {
        "float": parse_decimal,
        "date": parse_date,
        "json": parse_object,
        "endings": parse_auto_restart,
    }
)
