"""Typed load-rule definitions, row limits, column-type classification, and counts."""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

from etl_craft.core.enums_load_rules import (
    ALLOWED_ACTIONS,
    DEFAULT_ACTIONS,
    LIMIT_REQUIRED_ACTIONS,
    LoadAction,
    LoadProblem,
)
from etl_craft.core.errors import MetadataError, UsageError

_VARCHAR_LEN = re.compile(
    r"^(?:VARCHAR|CHAR|CHARACTER\s+VARYING|CHARACTER|NVARCHAR|NCHAR)\s*\(\s*(\d+)\s*\)$",
    re.IGNORECASE,
)
_DECIMAL_PS = re.compile(
    r"^(?:DECIMAL|NUMERIC|NUMBER)\s*\(\s*(\d+)\s*(?:,\s*(\d+)\s*)?\)$",
    re.IGNORECASE,
)
_TS_PREC = re.compile(r"^TIMESTAMP(?:\s*\(\s*\d+\s*\))?", re.IGNORECASE)


class ColumnKind(StrEnum):
    """Broad warehouse type family that determines which load problems can occur."""

    TEXT = "TEXT"
    INTEGER = "INTEGER"
    DECIMAL = "DECIMAL"
    FLOAT = "FLOAT"
    DATE = "DATE"
    TIMESTAMP = "TIMESTAMP"
    BOOLEAN = "BOOLEAN"
    BINARY = "BINARY"
    JSON = "JSON"
    COMPLEX = "COMPLEX"
    OTHER = "OTHER"


@dataclass(frozen=True)
class ColumnTypeInfo:
    """Parsed column type metadata used by load rules and validation."""

    raw: str
    kind: ColumnKind
    max_length: int | None = None
    precision: int | None = None
    scale: int | None = None
    min_int: int | None = None
    max_int: int | None = None
    with_tz: bool = False
    stored: str = ""
    """The warehouse's own name for the type, which casts use; messages keep ``raw``."""

    def __post_init__(self) -> None:
        """Take the declared name as the stored one until a warehouse gives its own."""
        if not self.stored:
            object.__setattr__(self, "stored", self.raw)


_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "TINYINT": (-128, 127),
    "SMALLINT": (-32768, 32767),
    "INT2": (-32768, 32767),
    "INT": (-2147483648, 2147483647),
    "INTEGER": (-2147483648, 2147483647),
    "INT4": (-2147483648, 2147483647),
    "BIGINT": (-9223372036854775808, 9223372036854775807),
    "INT8": (-9223372036854775808, 9223372036854775807),
    "HUGEINT": (
        -170141183460469231731687303715884105728,
        170141183460469231731687303715884105727,
    ),
}


def classify_type(data_type: str) -> ColumnTypeInfo:
    """Classify a declared or warehouse SQL type into its load-rule family."""
    raw = data_type.strip()
    upper = re.sub(r"\s+", " ", raw.upper())
    if m := _VARCHAR_LEN.fullmatch(upper):
        return ColumnTypeInfo(raw, ColumnKind.TEXT, max_length=int(m[1]))
    if upper in {"VARCHAR", "TEXT", "STRING", "CHAR", "CHARACTER VARYING", "NVARCHAR", "CLOB"}:
        return ColumnTypeInfo(raw, ColumnKind.TEXT)
    if upper in _INT_BOUNDS:
        lo, hi = _INT_BOUNDS[upper]
        return ColumnTypeInfo(raw, ColumnKind.INTEGER, min_int=lo, max_int=hi)
    if m := _DECIMAL_PS.fullmatch(upper):
        p = int(m[1])
        s = int(m[2]) if m[2] is not None else 0
        # Snowflake represents BIGINT as NUMBER(38,0) or NUMBER(19,0); DECIMAL(p,0) stays DECIMAL.
        return ColumnTypeInfo(raw, ColumnKind.DECIMAL, precision=p, scale=s)
    if upper in {"DECIMAL", "NUMERIC", "NUMBER"}:
        return ColumnTypeInfo(raw, ColumnKind.DECIMAL, precision=38, scale=0)
    if upper in {
        "FLOAT",
        "REAL",
        "DOUBLE",
        "DOUBLE PRECISION",
        "FLOAT4",
        "FLOAT8",
        "BINARY_DOUBLE",
    }:
        return ColumnTypeInfo(raw, ColumnKind.FLOAT)
    if upper == "DATE":
        return ColumnTypeInfo(raw, ColumnKind.DATE)
    if _TS_PREC.match(upper) or upper in {
        "TIMESTAMPTZ",
        "TIMESTAMP_TZ",
        "TIMESTAMP_NTZ",
        "TIMESTAMP_LTZ",
    }:
        with_tz = (
            "WITH TIME ZONE" in upper or upper in {"TIMESTAMPTZ", "TIMESTAMP_TZ", "TIMESTAMP_LTZ"}
        ) and "WITHOUT TIME ZONE" not in upper
        return ColumnTypeInfo(raw, ColumnKind.TIMESTAMP, with_tz=with_tz)
    if upper in {"BOOL", "BOOLEAN"}:
        return ColumnTypeInfo(raw, ColumnKind.BOOLEAN)
    if upper in {"BYTEA", "BLOB", "BINARY", "VARBINARY", "BYTES"} or re.fullmatch(
        r"(?:VAR)?BINARY\s*\(\s*\d+\s*\)", upper
    ):
        return ColumnTypeInfo(raw, ColumnKind.BINARY)
    if upper in {"JSON", "JSONB", "VARIANT"}:
        return ColumnTypeInfo(raw, ColumnKind.JSON)
    if upper.endswith("[]") or re.match(r"^(?:ARRAY|STRUCT|MAP)\b", upper):
        return ColumnTypeInfo(raw, ColumnKind.COMPLEX)
    return ColumnTypeInfo(raw, ColumnKind.OTHER)


def applicable_problems(info: ColumnTypeInfo, *, named_column: bool) -> frozenset[LoadProblem]:
    """Return which load problems can occur on a column of ``info``."""
    base = {LoadProblem.NULL_VALUE, LoadProblem.NULL_KEY, LoadProblem.DUPLICATE_KEY}
    if info.kind == ColumnKind.TEXT:
        if info.max_length is not None:
            base.add(LoadProblem.TEXT_TOO_LONG)
        if named_column:
            base.add(LoadProblem.EMPTY_TEXT)
        return frozenset(base)
    base.add(LoadProblem.EMPTY_TEXT)
    if info.kind in {ColumnKind.DATE, ColumnKind.TIMESTAMP}:
        base.add(LoadProblem.BAD_DATE)
        if info.kind == ColumnKind.DATE:
            base.add(LoadProblem.VALUE_CHANGES)
    elif info.kind in {ColumnKind.INTEGER, ColumnKind.DECIMAL, ColumnKind.FLOAT}:
        base.add(LoadProblem.BAD_NUMBER)
        if info.kind in {ColumnKind.INTEGER, ColumnKind.DECIMAL}:
            base.add(LoadProblem.VALUE_CHANGES)
    elif info.kind in {
        ColumnKind.BOOLEAN,
        ColumnKind.JSON,
        ColumnKind.BINARY,
        ColumnKind.COMPLEX,
        ColumnKind.OTHER,
    }:
        base.add(LoadProblem.BAD_VALUE)
    return frozenset(base)


@dataclass(frozen=True)
class RowLimit:
    """``ROW_LIMIT``: at most ``value`` rows, or ``value`` percent of the staged rows."""

    value: float
    percent: bool

    def rows(self, source: int) -> int:
        """Return how many of ``source`` rows the rule may act on."""
        return int(source * self.value / 100) if self.percent else int(self.value)

    def __str__(self) -> str:
        """Return the limit as written: ``100`` or ``0.5%``."""
        return f"{self.value:g}%" if self.percent else f"{self.value:g}"


def parse_row_limit(raw: str, where: str) -> RowLimit:
    """Parse ``ROW_LIMIT`` as a whole number of rows or a percentage ``0..100%``."""
    text = raw.strip()
    if text.endswith("%"):
        try:
            pct = float(text[:-1])
        except ValueError:
            pct = math.nan
        if math.isfinite(pct) and 0 <= pct <= 100:
            return RowLimit(pct, True)
    elif text.isdigit():
        return RowLimit(float(int(text)), False)
    raise MetadataError(
        f"{where}: ROW_LIMIT={raw!r}; expected a whole number of rows (such as 100) or a "
        "percentage between 0% and 100% (such as 5% or 100%); correct ROW_LIMIT"
    )


@dataclass(frozen=True)
class LoadRule:
    """One active row of ``CFG_LOAD_RULES`` for a task."""

    column_name: str | None
    problem: LoadProblem
    action: LoadAction
    row_limit: RowLimit | None = None
    date_format: str | None = None
    time_zone: str | None = None

    @property
    def scope_key(self) -> tuple[str | None, LoadProblem]:
        """Unique key within a task: lowercase column name (or None) and problem."""
        return (None if self.column_name is None else self.column_name.lower(), self.problem)


@dataclass(frozen=True)
class LoadRuleCount:
    """Per-attempt row count recorded in ``AUD_LOAD_RULE_COUNTS``."""

    column_name: str
    problem: LoadProblem
    action: LoadAction
    row_count: int

    def __post_init__(self) -> None:
        """Validate problem, offered action, column length and positive integer row count."""
        if not isinstance(self.column_name, str) or not (1 <= len(self.column_name) <= 255):
            raise UsageError(
                f"load_rule_counts.column_name={self.column_name!r}; expected 1 to 255 characters"
            )
        if not isinstance(self.problem, LoadProblem):
            raise UsageError(
                f"load_rule_counts.problem={self.problem!r}; expected a LoadProblem value"
            )
        if not isinstance(self.action, LoadAction) or self.action not in ALLOWED_ACTIONS.get(
            self.problem, ()
        ):
            raise UsageError(
                f"load_rule_counts.action={self.action!r} is not allowed for "
                f"PROBLEM={self.problem.value}"
            )
        if (
            isinstance(self.row_count, bool)
            or not isinstance(self.row_count, int)
            or self.row_count <= 0
        ):
            raise UsageError(
                f"load_rule_counts.row_count={self.row_count!r}; expected a positive integer"
            )


def extract_load_rule_counts(error: BaseException | None) -> tuple[LoadRuleCount, ...]:
    """Extract recorded ``LoadRuleCount`` rows from ``error`` or an interrupted prior failure."""
    seen: set[int] = set()
    cur = error
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        raw = getattr(cur, "load_rule_counts", ())
        if isinstance(raw, (tuple, list)) and raw:
            return tuple(item for item in raw if isinstance(item, LoadRuleCount))
        cur = cur.__cause__ or cur.__context__
    return ()


def sum_load_rule_counts(
    items: Iterable[LoadRuleCount],
) -> tuple[LoadRuleCount, ...]:
    """Sum ``LoadRuleCount`` rows by ``(column_name, problem, action)`` in deterministic order."""
    totals: dict[tuple[str, LoadProblem, LoadAction], int] = {}
    for item in items:
        key = (item.column_name, item.problem, item.action)
        totals[key] = totals.get(key, 0) + item.row_count
    return tuple(
        LoadRuleCount(col, prob, act, total)
        for (col, prob, act), total in sorted(
            totals.items(), key=lambda kv: (kv[0][0], kv[0][1].value, kv[0][2].value)
        )
        if total > 0
    )


def composite_duplicate_key_problem(
    task_label: str,
    column_name: str | None,
    problem: LoadProblem,
    merge_keys: Iterable[str],
) -> str | None:
    """Refuse a DUPLICATE_KEY rule naming one column when MERGE_KEY is composite."""
    keys = [k for k in merge_keys if k]
    if problem == LoadProblem.DUPLICATE_KEY and column_name is not None and len(keys) > 1:
        key_list = "|".join(keys)
        return (
            f"{task_label} ({column_name}, DUPLICATE_KEY): COLUMN_NAME={column_name!r} names one "
            f"column of composite MERGE_KEY={key_list!r}, whereas a duplicate concerns the whole "
            "key; expected an empty COLUMN_NAME; leave COLUMN_NAME empty in config/load_rules.csv"
        )
    return None


def resolve_rule(rules: Iterable[LoadRule], column_name: str, problem: LoadProblem) -> LoadRule:
    """Return the effective rule for ``(column_name, problem)``; named column wins over wildcard."""
    col_lower = column_name.lower()
    wildcard: LoadRule | None = None
    for rule in rules:
        if rule.problem != problem:
            continue
        if rule.column_name is not None and rule.column_name.lower() == col_lower:
            return rule
        if rule.column_name is None:
            wildcard = rule
    if wildcard is not None:
        return wildcard
    return LoadRule(None, problem, DEFAULT_ACTIONS[problem])


def reject_limit_migration_message(
    pipeline_code: str,
    task_code: str,
    limit_value: str,
    *,
    where: str = "task_parameters.csv",
    is_merge: bool = True,
) -> str:
    """Return the refusal naming the exact ``load_rules.csv`` rows replacing REJECT_LIMIT."""
    limit = limit_value.strip() or "100%"
    base_problems: tuple[LoadProblem, ...] = (
        LoadProblem.TEXT_TOO_LONG,
        LoadProblem.BAD_DATE,
        LoadProblem.BAD_NUMBER,
        LoadProblem.BAD_VALUE,
        LoadProblem.EMPTY_TEXT,
        LoadProblem.NULL_VALUE,
    )
    problems = (
        (*base_problems, LoadProblem.NULL_KEY, LoadProblem.DUPLICATE_KEY)
        if is_merge
        else base_problems
    )
    rows = "\n".join(
        f"  {pipeline_code},{task_code},,{p.value},REJECT,{limit},,,Y" for p in problems
    )
    return (
        f"{pipeline_code}.{task_code}: REJECT_LIMIT={limit_value!r} in {where} was replaced by "
        "config/load_rules.csv (and --param TASK.ROW_LIMIT for per-run overrides); remove "
        f"REJECT_LIMIT and add the rows you want to config/load_rules.csv:\n{rows}"
    )


def validate_rule_action(problem: LoadProblem, action: LoadAction, where: str) -> None:
    """Refuse an action that ``problem`` does not offer."""
    allowed = ALLOWED_ACTIONS[problem]
    if action not in allowed:
        choices = ", ".join(sorted(a.value for a in allowed))
        raise MetadataError(
            f"{where}: ACTION={action.value!r} is not allowed for PROBLEM={problem.value}; "
            f"expected one of {choices}; correct ACTION in load_rules.csv"
        )
    if action in LIMIT_REQUIRED_ACTIONS:
        return


def rules_from_rows(rows: Iterable[Mapping[str, object]]) -> tuple[LoadRule, ...]:
    """Decode ``CFG_LOAD_RULES`` mappings (from Engine DB or pinned definition) into LoadRules."""
    parsed: list[LoadRule] = []
    for row in rows:
        col = row.get("column_name")
        col_str = str(col).strip() if col is not None and str(col).strip() else None
        problem = LoadProblem(str(row["problem"]).strip().upper())
        action = LoadAction(str(row["action"]).strip().upper())
        raw_limit = row.get("row_limit")
        limit = (
            parse_row_limit(str(raw_limit), f"{col_str or '*'}.{problem.value}")
            if raw_limit is not None and str(raw_limit).strip()
            else None
        )
        fmt = row.get("date_format")
        fmt_str = str(fmt).strip() if fmt is not None and str(fmt).strip() else None
        tz = row.get("time_zone")
        tz_str = str(tz).strip() if tz is not None and str(tz).strip() else None
        parsed.append(LoadRule(col_str, problem, action, limit, fmt_str, tz_str))
    return tuple(parsed)
