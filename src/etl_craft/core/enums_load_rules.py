"""Enums for SQL and ingestion load rules (``CFG_LOAD_RULES`` and ``AUD_LOAD_RULE_COUNTS``)."""

from __future__ import annotations

from enum import StrEnum

from etl_craft.core.enums import SqlAction


class LoadProblem(StrEnum):
    """A value or key problem a load rule can govern."""

    TEXT_TOO_LONG = "TEXT_TOO_LONG"
    BAD_DATE = "BAD_DATE"
    BAD_NUMBER = "BAD_NUMBER"
    BAD_VALUE = "BAD_VALUE"
    EMPTY_TEXT = "EMPTY_TEXT"
    VALUE_CHANGES = "VALUE_CHANGES"
    NULL_VALUE = "NULL_VALUE"
    NULL_KEY = "NULL_KEY"
    DUPLICATE_KEY = "DUPLICATE_KEY"


class LoadAction(StrEnum):
    """What a load rule does when a row has a given problem."""

    FAIL = "FAIL"
    LOAD = "LOAD"
    REJECT = "REJECT"
    TRIM = "TRIM"
    SET_NULL = "SET_NULL"


class EpochFormat(StrEnum):
    """Named numeric epoch formats accepted in ``DATE_FORMAT``."""

    EPOCH_SECONDS = "EPOCH_SECONDS"
    EPOCH_MILLIS = "EPOCH_MILLIS"


ALLOWED_ACTIONS: dict[LoadProblem, frozenset[LoadAction]] = {
    LoadProblem.TEXT_TOO_LONG: frozenset({LoadAction.FAIL, LoadAction.REJECT, LoadAction.TRIM}),
    LoadProblem.BAD_DATE: frozenset({LoadAction.FAIL, LoadAction.REJECT, LoadAction.SET_NULL}),
    LoadProblem.BAD_NUMBER: frozenset({LoadAction.FAIL, LoadAction.REJECT, LoadAction.SET_NULL}),
    LoadProblem.BAD_VALUE: frozenset({LoadAction.FAIL, LoadAction.REJECT, LoadAction.SET_NULL}),
    LoadProblem.EMPTY_TEXT: frozenset({LoadAction.FAIL, LoadAction.REJECT, LoadAction.SET_NULL}),
    LoadProblem.VALUE_CHANGES: frozenset({LoadAction.LOAD, LoadAction.REJECT, LoadAction.FAIL}),
    LoadProblem.NULL_VALUE: frozenset({LoadAction.FAIL, LoadAction.REJECT}),
    LoadProblem.NULL_KEY: frozenset({LoadAction.FAIL, LoadAction.REJECT}),
    LoadProblem.DUPLICATE_KEY: frozenset({LoadAction.FAIL, LoadAction.REJECT}),
}

DEFAULT_ACTIONS: dict[LoadProblem, LoadAction] = {
    problem: LoadAction.LOAD if problem == LoadProblem.VALUE_CHANGES else LoadAction.FAIL
    for problem in LoadProblem
}

LIMIT_REQUIRED_ACTIONS: frozenset[LoadAction] = frozenset(
    {LoadAction.REJECT, LoadAction.TRIM, LoadAction.SET_NULL}
)

VALUE_PROBLEMS: frozenset[LoadProblem] = frozenset(
    {
        LoadProblem.TEXT_TOO_LONG,
        LoadProblem.BAD_DATE,
        LoadProblem.BAD_NUMBER,
        LoadProblem.BAD_VALUE,
        LoadProblem.EMPTY_TEXT,
        LoadProblem.VALUE_CHANGES,
    }
)

SCREENED = frozenset(
    {
        SqlAction.APPEND_TABLE,
        SqlAction.OVERWRITE_TABLE,
        SqlAction.SCD1_MERGE,
        SqlAction.SCD2_MERGE,
    }
)
"""The actions that take load rules: they write into a target whose types already exist."""
