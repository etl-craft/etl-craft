"""Warehouse-dialect SQL expressions for S7.CF load rules across all five warehouse families."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from etl_craft.core.enums_load_rules import LoadProblem
from etl_craft.core.load_rules import ColumnKind, ColumnTypeInfo, classify_type
from etl_craft.dialects.warehouse.base import WarehouseDialect
from etl_craft.dialects.warehouse.load_rules_dates import (
    DatePlanOptions,
    build_date_plan,
    validated_pg_cast_type,
)
from etl_craft.dialects.warehouse.metadata import declared_type
from etl_craft.dialects.warehouse.standard_rules import column_sql

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

_INT_RE = r"^[+-]?[0-9]+$"
_LEADING_ZERO_INT_RE = r"^[+-]?0[0-9]+$"
_DEC_RE = r"^[+-]?([0-9]+(\.[0-9]+)?|\.[0-9]+)$"
_BOOL_TRUE = "('true','t','yes','y','1')"
_BOOL_FALSE = "('false','f','no','n','0')"
_BOOL_ALL = "('true','false','t','f','yes','no','y','n','1','0')"


@dataclass(frozen=True)
class ColumnPlanOptions:
    """Per-column options passed to ``build_column_plan``."""

    named_empty_text: bool = False
    date_format: str | None = None
    time_zone: str | None = None
    check_value_changes: bool = False
    conn: Connection | None = None
    standard_cast: str = ""
    """On a generic warehouse, the CAST to the target column's type."""


@dataclass(frozen=True)
class ColumnPlan:
    """Generated SQL predicates and final cast expression for one target column."""

    column: str
    target_info: ColumnTypeInfo
    source_info: ColumnTypeInfo
    problem_conditions: dict[LoadProblem, tuple[str, str]]
    valid_expr: str
    trimmed_expr: str | None = None


def dialect_family(dialect: WarehouseDialect) -> str:
    """Map a concrete warehouse dialect to one of the five SQL families."""
    name = (dialect.sqlglot_dialect or "").lower()
    for family in ("postgres", "duckdb", "trino", "snowflake", "databricks"):
        if family in name:
            return family
    return name


def enforces_varchar_length(dialect: WarehouseDialect) -> bool:
    """Whether the warehouse itself refuses text longer than a declared VARCHAR(N) length."""
    return dialect_family(dialect) in {"postgres", "snowflake"}


def regex_match(dialect: WarehouseDialect, text_expr: str, pattern: str) -> str:
    """Return a boolean SQL expression testing whether ``text_expr`` matches ``pattern``."""
    family = dialect_family(dialect)
    escaped = pattern.replace("'", "''")
    if family == "postgres":
        return f"({text_expr} ~ '{escaped}')"
    if family == "duckdb":
        return f"regexp_full_match({text_expr}, '{escaped}')"
    if family == "trino":
        return f"regexp_like({text_expr}, '{escaped}')"
    if family == "snowflake":
        sf_pat = escaped.replace("\\", "\\\\")
        return f"REGEXP_LIKE({text_expr}, '{sf_pat}')"
    if family == "databricks":
        db_pat = escaped.replace("\\", "\\\\")
        return f"({text_expr} RLIKE '{db_pat}')"
    return f"regexp_like({text_expr}, '{escaped}')"


def _as_text(dialect: WarehouseDialect, expr: str) -> str:
    return f"CAST({expr} AS {dialect.string_type})"


def _safe_cast_valid(
    dialect: WarehouseDialect,
    expr: str,
    target_sql_type: str,
    conn: Connection | None = None,
) -> str:
    family = dialect_family(dialect)
    if family == "postgres":
        literal = validated_pg_cast_type(target_sql_type)
        fn = dialect.input_validity_function(conn) or "pg_input_is_valid"
        return f"{fn}({_as_text(dialect, expr)}, '{literal}')"
    if family == "snowflake":
        return f"TRY_CAST({_as_text(dialect, expr)} AS {target_sql_type}) IS NOT NULL"
    return f"{dialect.safe_cast}({expr} AS {target_sql_type}) IS NOT NULL"


def _safe_cast_expr(
    dialect: WarehouseDialect,
    expr: str,
    target_sql_type: str,
    conn: Connection | None = None,
) -> str:
    family = dialect_family(dialect)
    if family == "postgres":
        literal = validated_pg_cast_type(target_sql_type)
        fn = dialect.input_validity_function(conn) or "pg_input_is_valid"
        txt = _as_text(dialect, expr)
        return f"CASE WHEN {fn}({txt}, '{literal}') THEN CAST({txt} AS {literal}) END"
    if family == "snowflake":
        return f"TRY_CAST({_as_text(dialect, expr)} AS {target_sql_type})"
    return f"{dialect.safe_cast}({expr} AS {target_sql_type})"


def _substring(dialect: WarehouseDialect, text_expr: str, max_len: int) -> str:
    return f"SUBSTRING({text_expr}, 1, {max_len})"


def _length(dialect: WarehouseDialect, text_expr: str) -> str:
    return (
        f"CHAR_LENGTH({text_expr})"
        if dialect_family(dialect) == "postgres"
        else f"LENGTH({text_expr})"
    )


def finite_float_cond(dialect: WarehouseDialect, col: str) -> str:
    """Return a SQL predicate that is true only when a FLOAT/DOUBLE value is finite."""
    family = dialect_family(dialect)
    if family == "postgres":
        return (
            f"({col} NOT IN ('NaN'::double precision, "
            "'Infinity'::double precision, '-Infinity'::double precision))"
        )
    if family == "duckdb":
        return f"isfinite({col})"
    if family == "trino":
        return f"(NOT is_nan({col}) AND NOT is_infinite({col}))"
    if family == "snowflake":
        return (
            f"({col} = {col} AND LOWER(CAST({col} AS VARCHAR)) NOT IN "
            "('nan', 'inf', '-inf', 'infinity', '-infinity'))"
        )
    return f"(ABS({col}) < CAST('Infinity' AS DOUBLE))"


def _integer_plan(
    dialect: WarehouseDialect,
    col: str,
    target_info: ColumnTypeInfo,
    source_info: ColumnTypeInfo,
    opts: ColumnPlanOptions,
    non_empty: str,
) -> tuple[dict[LoadProblem, tuple[str, str]], str]:
    conn = opts.conn
    txt = _as_text(dialect, col)
    problems: dict[LoadProblem, tuple[str, str]] = {}
    lo, hi = target_info.min_int, target_info.max_int
    if source_info.kind == ColumnKind.TEXT:
        cast_ok = _safe_cast_valid(dialect, txt, target_info.stored, conn)
        range_ok = (
            f"({_safe_cast_expr(dialect, txt, 'BIGINT', conn)} BETWEEN {lo} AND {hi})"
            if lo is not None and hi is not None
            else "TRUE"
        )
        ok_cond = f"({regex_match(dialect, txt, _INT_RE)} AND {cast_ok} AND {range_ok})"
        problems[LoadProblem.BAD_NUMBER] = (
            f"({non_empty} AND NOT {ok_cond})",
            f"BAD_NUMBER: does not fit {target_info.raw}",
        )
        if opts.check_value_changes:
            lz_match = regex_match(dialect, txt, _LEADING_ZERO_INT_RE)
            problems[LoadProblem.VALUE_CHANGES] = (
                f"({non_empty} AND {ok_cond} AND {lz_match})",
                f"VALUE_CHANGES: leading zeros lost in {target_info.raw}",
            )
        casted = _safe_cast_expr(dialect, txt, target_info.stored, conn)
        return (
            problems,
            f"CASE WHEN {ok_cond} THEN {casted} END",
        )
    if source_info.kind in {ColumnKind.DECIMAL, ColumnKind.FLOAT}:
        finite = finite_float_cond(dialect, col) if source_info.kind == ColumnKind.FLOAT else "TRUE"
        rounded = (
            f"(CASE WHEN {finite} THEN "
            f"(CASE WHEN {col} >= 0 THEN FLOOR({col} + 0.5) ELSE CEIL({col} - 0.5) END) END)"
        )
        bounds = (
            f"({rounded} BETWEEN {lo} AND {hi})" if lo is not None and hi is not None else "TRUE"
        )
        in_range = f"({finite} AND {bounds})"
        problems[LoadProblem.BAD_NUMBER] = (
            f"({col} IS NOT NULL AND NOT {in_range})",
            f"BAD_NUMBER: does not fit {target_info.raw}",
        )
        if opts.check_value_changes:
            problems[LoadProblem.VALUE_CHANGES] = (
                f"({col} IS NOT NULL AND {in_range} AND {col} <> {rounded})",
                f"VALUE_CHANGES: fractional part rounded for {target_info.raw}",
            )
        return (
            problems,
            f"CASE WHEN {in_range} THEN CAST({rounded} AS {target_info.stored}) END",
        )
    if source_info.kind != ColumnKind.INTEGER or (
        lo is not None and source_info.min_int is not None and source_info.min_int < lo
    ):
        ok_cond = _safe_cast_valid(dialect, col, target_info.stored, conn)
        problems[LoadProblem.BAD_NUMBER] = (
            f"({col} IS NOT NULL AND NOT ({ok_cond}))",
            f"BAD_NUMBER: does not fit {target_info.raw}",
        )
        return problems, _safe_cast_expr(dialect, col, target_info.stored, conn)
    return problems, f"CAST({col} AS {target_info.stored})"


def _decimal_plan(
    dialect: WarehouseDialect,
    col: str,
    target_info: ColumnTypeInfo,
    source_info: ColumnTypeInfo,
    opts: ColumnPlanOptions,
    non_empty: str,
) -> tuple[dict[LoadProblem, tuple[str, str]], str]:
    conn = opts.conn
    txt = _as_text(dialect, col)
    problems: dict[LoadProblem, tuple[str, str]] = {}
    s = target_info.scale or 0
    if source_info.kind == ColumnKind.TEXT:
        dec_ok = regex_match(dialect, txt, _DEC_RE)
        ok_cond = f"({dec_ok} AND {_safe_cast_valid(dialect, txt, target_info.stored, conn)})"
        problems[LoadProblem.BAD_NUMBER] = (
            f"({non_empty} AND NOT {ok_cond})",
            f"BAD_NUMBER: does not fit {target_info.raw}",
        )
        if opts.check_value_changes:
            round_re = r"\.[0-9]*[1-9][0-9]*$" if s == 0 else rf"\.[0-9]{{{s}}}[0-9]*[1-9][0-9]*$"
            problems[LoadProblem.VALUE_CHANGES] = (
                f"({non_empty} AND {ok_cond} AND {regex_match(dialect, txt, f'.*{round_re}')})",
                f"VALUE_CHANGES: rounded to scale {s} in {target_info.raw}",
            )
        casted = _safe_cast_expr(dialect, txt, target_info.stored, conn)
        return (
            problems,
            f"CASE WHEN {ok_cond} THEN {casted} END",
        )
    finite = finite_float_cond(dialect, col) if source_info.kind == ColumnKind.FLOAT else "TRUE"
    ok_cond = f"({finite} AND {_safe_cast_valid(dialect, col, target_info.stored, conn)})"
    problems[LoadProblem.BAD_NUMBER] = (
        f"({col} IS NOT NULL AND NOT ({ok_cond}))",
        f"BAD_NUMBER: does not fit {target_info.raw}",
    )
    casted = (
        f"CASE WHEN {ok_cond} THEN {_safe_cast_expr(dialect, col, target_info.stored, conn)} END"
        if source_info.kind == ColumnKind.FLOAT
        else _safe_cast_expr(dialect, col, target_info.stored, conn)
    )
    if opts.check_value_changes and source_info.kind in {ColumnKind.DECIMAL, ColumnKind.FLOAT}:
        if dialect_family(dialect) == "postgres":
            cmp_cond = (
                f"(CAST({col} AS NUMERIC) <> CAST({casted} AS NUMERIC))"
                if source_info.kind == ColumnKind.DECIMAL
                else f"({col} <> CAST({casted} AS {source_info.raw}))"
            )
            problems[LoadProblem.VALUE_CHANGES] = (
                f"({col} IS NOT NULL AND {ok_cond} AND {cmp_cond})",
                f"VALUE_CHANGES: rounded to scale {s} in {target_info.raw}",
            )
        elif (
            source_info.kind == ColumnKind.FLOAT
            or source_info.scale is None
            or source_info.scale > s
        ):
            back = _safe_cast_expr(dialect, casted, source_info.raw, conn)
            problems[LoadProblem.VALUE_CHANGES] = (
                f"({col} IS NOT NULL AND {ok_cond} AND ({back} IS NULL OR {col} <> {back}))",
                f"VALUE_CHANGES: rounded to scale {s} in {target_info.raw}",
            )
    return problems, casted


def _scalar_plan(
    dialect: WarehouseDialect,
    col: str,
    target_info: ColumnTypeInfo,
    source_info: ColumnTypeInfo,
    non_empty: str,
    conn: Connection | None = None,
) -> tuple[dict[LoadProblem, tuple[str, str]], str]:
    txt = _as_text(dialect, col)
    problems: dict[LoadProblem, tuple[str, str]] = {}
    if target_info.kind == ColumnKind.FLOAT:
        if source_info.kind == ColumnKind.FLOAT:
            return problems, col
        ok_cond = _safe_cast_valid(dialect, col, target_info.stored, conn)
        problems[LoadProblem.BAD_NUMBER] = (
            f"({non_empty} AND NOT ({ok_cond}))",
            f"BAD_NUMBER: does not fit {target_info.raw}",
        )
        return problems, _safe_cast_expr(dialect, col, target_info.stored, conn)
    if target_info.kind == ColumnKind.BOOLEAN:
        if source_info.kind == ColumnKind.BOOLEAN:
            return problems, col
        low = f"LOWER({txt})"
        problems[LoadProblem.BAD_VALUE] = (
            f"({non_empty} AND NOT ({low} IN {_BOOL_ALL}))",
            "BAD_VALUE: expected boolean (true/false, t/f, yes/no, y/n, 1/0)",
        )
        return (
            problems,
            f"CASE WHEN {low} IN {_BOOL_TRUE} THEN TRUE WHEN {low} IN {_BOOL_FALSE} THEN FALSE END",
        )
    ok_cond = _safe_cast_valid(dialect, col, target_info.stored, conn)
    problems[LoadProblem.BAD_VALUE] = (
        f"({non_empty} AND NOT ({ok_cond}))",
        f"BAD_VALUE: does not cast to {target_info.raw}",
    )
    return problems, _safe_cast_expr(dialect, col, target_info.stored, conn)


_PASSTHROUGH_KINDS = frozenset({ColumnKind.BINARY, ColumnKind.COMPLEX})


def _target_info(dialect: WarehouseDialect, target_type: str) -> ColumnTypeInfo:
    """Classify a target's type and name it as this warehouse does."""
    info = classify_type("BIGINT" if dialect.is_bigint_type(target_type) else target_type)
    return replace(info, stored=declared_type(dialect, info.raw) or info.raw)


def _standard_plan(
    dialect: WarehouseDialect, col: str, types: tuple[str, str], opts: ColumnPlanOptions
) -> ColumnPlan:
    """Plan a column with the checks standard SQL can make."""
    info = classify_type(types[0])
    problems, value, trimmed = column_sql(
        col, info, opts.standard_cast, dialect.as_text, named_empty_text=opts.named_empty_text
    )
    return ColumnPlan(col, info, classify_type(types[1]), problems, value, trimmed)


def build_column_plan(
    dialect: WarehouseDialect,
    col: str,
    target_type: str,
    source_type: str,
    opts: ColumnPlanOptions | None = None,
    *,
    conn: Connection | None = None,
) -> ColumnPlan:
    """Build load-rule problem predicates and final cast expression for one column."""
    base_opts = opts or ColumnPlanOptions()
    if dialect.standard_sql:
        return _standard_plan(dialect, col, (target_type, source_type), base_opts)
    effective_conn = conn if conn is not None else base_opts.conn
    options = ColumnPlanOptions(
        base_opts.named_empty_text,
        base_opts.date_format,
        base_opts.time_zone,
        base_opts.check_value_changes,
        effective_conn,
    )
    target_info = _target_info(dialect, target_type)
    source_info = classify_type(source_type)
    txt = _as_text(dialect, col)
    problems: dict[LoadProblem, tuple[str, str]] = {}
    if source_info.kind == ColumnKind.TEXT and (
        target_info.kind != ColumnKind.TEXT or options.named_empty_text
    ):
        problems[LoadProblem.EMPTY_TEXT] = (
            f"({col} IS NOT NULL AND {txt} = '')",
            f"EMPTY_TEXT: empty text for {target_type}",
        )
    non_empty = (
        f"({col} IS NOT NULL AND {txt} <> '')"
        if LoadProblem.EMPTY_TEXT in problems
        else f"({col} IS NOT NULL)"
    )
    if target_info.kind == source_info.kind and target_info.kind in _PASSTHROUGH_KINDS:
        return ColumnPlan(col, target_info, source_info, {}, col)
    if target_info.kind == ColumnKind.TEXT:
        trimmed = None
        if target_info.max_length is not None:
            n = target_info.max_length
            problems[LoadProblem.TEXT_TOO_LONG] = (
                f"({col} IS NOT NULL AND {_length(dialect, txt)} > {n})",
                f"TEXT_TOO_LONG: longer than {n} characters",
            )
            trimmed = _substring(dialect, txt, n)
        return ColumnPlan(col, target_info, source_info, problems, txt, trimmed)
    if target_info.kind in {ColumnKind.DATE, ColumnKind.TIMESTAMP}:
        extra, valid_expr = build_date_plan(
            dialect,
            col,
            target_info,
            source_info,
            DatePlanOptions(
                options.date_format,
                options.time_zone,
                options.check_value_changes,
                effective_conn,
            ),
            non_empty,
        )
    elif target_info.kind == ColumnKind.INTEGER:
        extra, valid_expr = _integer_plan(
            dialect, col, target_info, source_info, options, non_empty
        )
    elif target_info.kind == ColumnKind.DECIMAL:
        extra, valid_expr = _decimal_plan(
            dialect, col, target_info, source_info, options, non_empty
        )
    else:
        extra, valid_expr = _scalar_plan(
            dialect, col, target_info, source_info, non_empty, effective_conn
        )
    return ColumnPlan(col, target_info, source_info, problems | extra, valid_expr)


def needs_default_check(
    dialect: WarehouseDialect,
    target_type: str,
    source_type: str,
    physical_type: str | None = None,
) -> bool:
    """Whether a column needs screening even when the task has no load rules (Rule 5)."""
    target_info = _target_info(dialect, target_type)
    source_info = classify_type(source_type)
    if target_info.kind == ColumnKind.TEXT and target_info.max_length is not None:
        if not enforces_varchar_length(dialect):
            return True
        if physical_type is not None:
            phys_info = classify_type(physical_type)
            if phys_info.max_length is None or phys_info.max_length > target_info.max_length:
                return True
        return False
    if target_info.kind == ColumnKind.INTEGER and source_info.kind in {
        ColumnKind.DECIMAL,
        ColumnKind.FLOAT,
    }:
        return True
    if (
        target_info.kind == ColumnKind.DECIMAL
        and source_info.kind == ColumnKind.FLOAT
        and dialect_family(dialect) == "postgres"
    ):
        return True
    return source_info.kind == ColumnKind.TEXT and target_info.kind in {
        ColumnKind.DATE,
        ColumnKind.TIMESTAMP,
        ColumnKind.INTEGER,
        ColumnKind.DECIMAL,
        ColumnKind.BOOLEAN,
    }
