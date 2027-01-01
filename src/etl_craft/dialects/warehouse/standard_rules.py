"""Load rules in standard SQL, which cannot try a conversion and go on when it fails."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.load_rules import ColumnKind, ColumnTypeInfo, LoadRule

VALUE = "etl_value"
"""Stands for the value in a column's CAST."""

DATABASE_ONLY = frozenset({LoadProblem.BAD_DATE, LoadProblem.BAD_NUMBER, LoadProblem.BAD_VALUE})
"""Problems only the database itself can find, by failing the statement."""


def uploads_problem(target: str) -> str:
    """Say why uploaded rows cannot go into a table that every run replaces."""
    return (
        f"CREATE_TABLE {target}: uploaded rows need a table that is kept on a generic warehouse; "
        "create it with SETUP_TABLE and write it with another action"
    )


def rule_problems(rules: Iterable[LoadRule]) -> list[str]:
    """Say which rules a generic warehouse cannot apply, and what to write instead."""
    found = []
    for rule in rules:
        where = f"load_rules.csv: COLUMN_NAME={rule.column_name or '(all)'}, PROBLEM={rule.problem}"
        if rule.problem in DATABASE_ONLY and rule.action != LoadAction.FAIL:
            found.append(
                f"{where}, ACTION={rule.action}: a generic warehouse can only FAIL there, because "
                "standard SQL cannot test whether a value converts; write ACTION=FAIL, or clean "
                "the value in the SELECT or the script"
            )
        elif rule.problem == LoadProblem.VALUE_CHANGES and rule.action != LoadAction.LOAD:
            found.append(
                f"{where}, ACTION={rule.action}: a generic warehouse can only LOAD there, because "
                "standard SQL cannot test whether a value changes; write ACTION=LOAD, or round "
                "the value yourself"
            )
        for setting, value in (("DATE_FORMAT", rule.date_format), ("TIME_ZONE", rule.time_zone)):
            if value is not None:
                found.append(
                    f"{where}, {setting}={value}: a generic warehouse reads dates only as the "
                    f"database does; leave {setting} empty and convert the date in the SELECT or "
                    "the script"
                )
    return found


def column_sql(
    column: str,
    info: ColumnTypeInfo,
    cast: str,
    as_text: Callable[[str], str],
    *,
    named_empty_text: bool,
) -> tuple[dict[LoadProblem, tuple[str, str]], str, str | None]:
    """Return a column's problem conditions, its converted value and its text cut to length.

    The value is NULL where a condition holds, so that converting it cannot fail the statement.
    """
    text = as_text(column)
    problems: dict[LoadProblem, tuple[str, str]] = {}
    if info.kind in {ColumnKind.BINARY, ColumnKind.COMPLEX}:
        return problems, column, None
    if info.kind != ColumnKind.TEXT or named_empty_text:
        problems[LoadProblem.EMPTY_TEXT] = (
            f"{text} = ''",
            f"EMPTY_TEXT: empty text for {info.raw}",
        )
    trimmed = None
    if info.kind == ColumnKind.TEXT and info.max_length is not None:
        problems[LoadProblem.TEXT_TOO_LONG] = (
            f"CHAR_LENGTH({text}) > {info.max_length}",
            f"TEXT_TOO_LONG: longer than {info.max_length} characters",
        )
        trimmed = f"SUBSTRING({text} FROM 1 FOR {info.max_length})"
    value = text if info.kind == ColumnKind.TEXT else cast.replace(VALUE, column)
    if problems:
        bad = " OR ".join(condition for condition, _ in problems.values())
        value = f"CASE WHEN {bad} THEN NULL ELSE {value} END"
    return problems, value, trimmed
