"""Single data-driven load-rule matrix executed by both SQL actions and Python landings.

Sections that require a ``MERGE_KEY`` (``keys``, ``multi_reject``) or merge actions
(``merge_diagnosis``) stay in ``fixtures/sql_load_rules.py`` because a landing table has no merge
key and is not an ``SCD1_MERGE`` / ``SCD2_MERGE``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.load_rules import LoadRule, RowLimit

DOUBLE_TYPE = "__DOUBLE__"
"""Resolved to ``DOUBLE PRECISION`` on PostgreSQL and ``DOUBLE`` on other warehouses."""


def rule(
    col: str | None,
    problem: LoadProblem,
    action: LoadAction,
    limit: int | None = None,
    *,
    fmt: str | None = None,
    tz: str | None = None,
) -> LoadRule:
    return LoadRule(
        col,
        problem,
        action,
        None if limit is None else RowLimit(float(limit), False),
        fmt,
        tz,
    )


@dataclass(frozen=True)
class TypedVal:
    """Value with an explicit SQL type cast for the SQL runner while keeping the Python value."""

    py: object
    sql_type: str


@dataclass(frozen=True)
class MatrixCase:
    """One (rows, rules, expected outcome) case run identically by SQL and replace_landing."""

    name: str
    rows: tuple[dict[str, object], ...]
    rules: tuple[LoadRule, ...] = ()
    expect_error: str | None = None
    expect_in_error: tuple[str, ...] = ()
    expect_rows: tuple[tuple[object, ...], ...] | None = None
    expect_inserts: int | None = None
    expect_rejects: int = 0


@dataclass(frozen=True)
class MatrixTable:
    """One declared table schema and the ordered cases that run against it."""

    suffix: str
    columns: tuple[tuple[str, str, str], ...]
    cases: tuple[MatrixCase, ...]


def resolve_columns(
    columns: tuple[tuple[str, str, str], ...], *, is_postgres: bool
) -> list[tuple[str, str, str]]:
    dbl = "DOUBLE PRECISION" if is_postgres else "DOUBLE"
    return [(c, dbl if t == DOUBLE_TYPE else t, n) for c, t, n in columns]


def unwrap_py_rows(rows: tuple[dict[str, object], ...]) -> list[dict[str, object]]:
    return [{k: (v.py if isinstance(v, TypedVal) else v) for k, v in r.items()} for r in rows]


def _sql_literal(val: object, *, is_postgres: bool) -> str:
    dbl = "DOUBLE PRECISION" if is_postgres else "DOUBLE"
    if isinstance(val, TypedVal):
        sql_t = dbl if val.sql_type == DOUBLE_TYPE else val.sql_type
        py = val.py
        if py is None:
            return f"CAST(NULL AS {sql_t})"
        if isinstance(py, float):
            if math.isnan(py):
                return f"CAST('NaN' AS {sql_t})"
            if math.isinf(py):
                lit = "-Infinity" if py < 0 else "Infinity"
                return f"CAST('{lit}' AS {sql_t})"
            return f"CAST({py!r} AS {sql_t})"
        if isinstance(py, Decimal):
            return f"CAST('{format(py, 'f')}' AS {sql_t})"
        if isinstance(py, str):
            escaped = py.replace("'", "''")
            return f"CAST('{escaped}' AS {sql_t})"
        return f"CAST({py} AS {sql_t})"
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, int):
        return f"CAST({val} AS BIGINT)"
    if isinstance(val, float):
        if math.isnan(val):
            return f"CAST('NaN' AS {dbl})"
        if math.isinf(val):
            lit = "-Infinity" if val < 0 else "Infinity"
            return f"CAST('{lit}' AS {dbl})"
        return f"CAST({val!r} AS {dbl})"
    if isinstance(val, Decimal):
        return f"CAST('{format(val, 'f')}' AS DECIMAL)"
    if isinstance(val, datetime):
        return f"TIMESTAMP '{val.strftime('%Y-%m-%d %H:%M:%S')}'"
    if isinstance(val, date):
        return f"DATE '{val.isoformat()}'"
    if isinstance(val, str):
        escaped = val.replace("'", "''")
        return f"'{escaped}'"
    raise TypeError(f"Unsupported matrix literal: {val!r}")


def rows_to_sql(
    rows: tuple[dict[str, object], ...],
    col_names: tuple[str, ...],
    *,
    is_postgres: bool,
) -> str:
    """Render ``rows`` as a portable ``SELECT ... UNION ALL SELECT ...`` query."""
    selects: list[str] = []
    for idx, row in enumerate(rows):
        parts = []
        for col in col_names:
            lit = _sql_literal(row[col], is_postgres=is_postgres)
            parts.append(f"{lit} AS {col}" if idx == 0 else lit)
        selects.append("SELECT " + ", ".join(parts))
    return " UNION ALL ".join(selects)


def _norm_dt(val: object) -> object:
    if isinstance(val, datetime):
        return val.astimezone(UTC).replace(tzinfo=None) if val.tzinfo is not None else val
    return val


def _val_equal(got: object, exp: object) -> bool:
    got_n = _norm_dt(got)
    exp_n = _norm_dt(exp)
    if isinstance(exp_n, float) and isinstance(got_n, float):
        if math.isnan(exp_n):
            return math.isnan(got_n)
        if math.isinf(exp_n):
            return math.isinf(got_n) and (got_n > 0) == (exp_n > 0)
    return bool(got_n == exp_n)


def assert_rows_match(got_rows: list[tuple[object, ...]], exp_rows: tuple[tuple[object, ...], ...]):
    got_sorted = sorted(got_rows, key=lambda r: r[0])
    assert len(got_sorted) == len(exp_rows), f"got {got_sorted!r}, expected {exp_rows!r}"
    for g_row, e_row in zip(got_sorted, exp_rows, strict=True):
        assert len(g_row) == len(e_row), f"got {g_row!r}, expected {e_row!r}"
        for g_val, e_val in zip(g_row, e_row, strict=True):
            assert _val_equal(g_val, e_val), f"got {got_sorted!r}, expected {exp_rows!r}"


def fetch_and_assert_rows(
    w,
    tbl: str,
    col_names: tuple[str, ...],
    exp_rows: tuple[tuple[object, ...], ...],
    *,
    dialect_key: str,
) -> None:
    """Fetch rows from ``tbl`` and compare, checking stored NaN inside the warehouse."""
    nan_cols = [
        idx
        for idx in range(len(col_names))
        if any(isinstance(r[idx], float) and math.isnan(r[idx]) for r in exp_rows)
    ]
    if not nan_cols:
        got = w.rows(f"SELECT {', '.join(col_names)} FROM {w.name(tbl)}")
        assert_rows_match(got, exp_rows)
        return
    dbl = "DOUBLE PRECISION" if dialect_key == "postgres" else "DOUBLE"
    nan_exprs = [
        f"is_nan({col_names[i]})"
        if "trino" in dialect_key
        else f"({col_names[i]} = CAST('NaN' AS {dbl}))"
        for i in nan_cols
    ]
    raw_rows = w.rows(f"SELECT {', '.join(col_names)}, {', '.join(nan_exprs)} FROM {w.name(tbl)}")
    got_sorted = sorted(raw_rows, key=lambda r: r[0])
    assert len(got_sorted) == len(exp_rows), f"got {got_sorted!r}, expected {exp_rows!r}"
    n_cols = len(col_names)
    for g_full, e_row in zip(got_sorted, exp_rows, strict=True):
        g_vals = g_full[:n_cols]
        g_nans = dict(zip(nan_cols, g_full[n_cols:], strict=True))
        for idx, (g_val, e_val) in enumerate(zip(g_vals, e_row, strict=True)):
            if isinstance(e_val, float) and math.isnan(e_val):
                assert g_nans[idx] is True, (
                    f"expected NaN for {col_names[idx]} (got {g_val!r}, is_nan={g_nans[idx]!r})"
                )
            else:
                assert _val_equal(g_val, e_val), f"got {got_sorted!r}, expected {exp_rows!r}"


_TEXT_SRC = (
    {"id": 1, "code": "Bengaluru", "note": ""},
    {"id": 2, "code": "Pune", "note": "hi"},
)

_TEXT_SECTION = (
    MatrixTable(
        suffix="",
        columns=(("id", "BIGINT", "Y"), ("code", "VARCHAR(5)", "Y"), ("note", "VARCHAR(10)", "Y")),
        cases=(
            MatrixCase(
                name="t_text_fail",
                rows=({"id": 1, "code": "Bengaluru", "note": "ok"},),
                expect_error=r"(?is)TEXT_TOO_LONG.*code|code.*TEXT_TOO_LONG",
                expect_in_error=("Bengaluru",),
            ),
            MatrixCase(
                name="t_text_trim",
                rows=_TEXT_SRC,
                rules=(
                    rule("code", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, 5),
                    rule("note", LoadProblem.EMPTY_TEXT, LoadAction.SET_NULL, 5),
                ),
                expect_inserts=2,
                expect_rows=((1, "Benga", None), (2, "Pune", "hi")),
            ),
            MatrixCase(
                name="t_text_reject",
                rows=_TEXT_SRC,
                rules=(
                    rule("code", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, 5),
                    rule("note", LoadProblem.EMPTY_TEXT, LoadAction.REJECT, 5),
                ),
                expect_inserts=1,
                expect_rejects=1,
                expect_rows=((2, "Pune", "hi"),),
            ),
            MatrixCase(
                name="t_text_rej_only",
                rows=_TEXT_SRC,
                rules=(rule("code", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 5),),
                expect_inserts=1,
                expect_rejects=1,
                expect_rows=((2, "Pune", "hi"),),
            ),
            MatrixCase(
                name="t_text_empty_fail",
                rows=_TEXT_SRC,
                rules=(
                    rule("code", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, 5),
                    rule("note", LoadProblem.EMPTY_TEXT, LoadAction.FAIL),
                ),
                expect_error="EMPTY_TEXT",
            ),
        ),
    ),
)

_DATE_FMT_SRC = (
    {"id": 1, "d": "05/06/2026"},
    {"id": 2, "d": "31/02/2026"},
    {"id": 3, "d": "not-a-date"},
)

_DATE_SECTION = (
    MatrixTable(
        suffix="",
        columns=(("id", "BIGINT", "Y"), ("d", "DATE", "Y")),
        cases=(
            MatrixCase(
                name="t_date_iso_fail",
                rows=({"id": 1, "d": "05/06/2026"},),
                expect_error="BAD_DATE",
            ),
            MatrixCase(
                name="t_date_iso_ok",
                rows=({"id": 1, "d": "2026-06-05"},),
                expect_inserts=1,
                expect_rows=((1, date(2026, 6, 5)),),
            ),
            MatrixCase(
                name="t_date_fmt",
                rows=_DATE_FMT_SRC,
                rules=(rule("d", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YYYY"),),
                expect_inserts=1,
                expect_rejects=2,
                expect_rows=((1, date(2026, 6, 5)),),
            ),
            MatrixCase(
                name="t_date_null",
                rows=_DATE_FMT_SRC,
                rules=(rule("d", LoadProblem.BAD_DATE, LoadAction.SET_NULL, 5, fmt="DD/MM/YYYY"),),
                expect_inserts=3,
                expect_rows=((1, date(2026, 6, 5)), (2, None), (3, None)),
            ),
            MatrixCase(
                name="t_date_empty_fail",
                rows=({"id": 1, "d": ""},),
                expect_error="EMPTY_TEXT",
            ),
            MatrixCase(
                name="t_date_empty_null",
                rows=({"id": 1, "d": ""},),
                rules=(rule("d", LoadProblem.EMPTY_TEXT, LoadAction.SET_NULL, 5),),
                expect_inserts=1,
                expect_rows=((1, None),),
            ),
        ),
    ),
)

_DATE_EXT_SECTION = (
    MatrixTable(
        suffix="",
        columns=(("id", "BIGINT", "Y"), ("d", "DATE", "Y")),
        cases=(
            MatrixCase(
                name="t_date_yy",
                rows=(
                    {"id": 1, "d": "05/06/26"},
                    {"id": 2, "d": "05/06/99"},
                    {"id": 3, "d": "31/02/26"},
                ),
                rules=(rule("d", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YY"),),
                expect_inserts=2,
                expect_rejects=1,
                expect_rows=((1, date(2026, 6, 5)), (2, date(1999, 6, 5))),
            ),
            MatrixCase(
                name="t_date_mon",
                rows=({"id": 1, "d": "05-JUN-2026"}, {"id": 2, "d": "31-FEB-2026"}),
                rules=(rule("d", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD-MON-YYYY"),),
                expect_inserts=1,
                expect_rejects=1,
                expect_rows=((1, date(2026, 6, 5)),),
            ),
            MatrixCase(
                name="t_date_month",
                rows=({"id": 1, "d": "05-June-2026"}, {"id": 2, "d": "31-February-2026"}),
                rules=(rule("d", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD-MONTH-YYYY"),),
                expect_inserts=1,
                expect_rejects=1,
                expect_rows=((1, date(2026, 6, 5)),),
            ),
            MatrixCase(
                name="t_date_already_typed",
                rows=({"id": 1, "d": date(2026, 6, 5)},),
                rules=(rule("d", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YYYY"),),
                expect_inserts=1,
                expect_rows=((1, date(2026, 6, 5)),),
            ),
            MatrixCase(
                name="t_ts_to_date_with_fmt",
                rows=({"id": 1, "d": datetime(2026, 6, 5, 14, 30, 0)},),
                rules=(rule("d", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YYYY"),),
                expect_inserts=1,
                expect_rows=((1, date(2026, 6, 5)),),
            ),
        ),
    ),
)

_TIMESTAMP_SECTION = (
    MatrixTable(
        suffix="",
        columns=(("id", "BIGINT", "Y"), ("ts", "TIMESTAMP", "Y")),
        cases=(
            MatrixCase(
                name="t_ts_fmt",
                rows=({"id": 1, "ts": "05/06/2026 14:30:00"},),
                rules=(
                    rule(
                        "ts",
                        LoadProblem.BAD_DATE,
                        LoadAction.REJECT,
                        5,
                        fmt="DD/MM/YYYY HH24:MI:SS",
                    ),
                ),
                expect_inserts=1,
                expect_rows=((1, datetime(2026, 6, 5, 14, 30, 0)),),
            ),
            MatrixCase(
                name="t_ts_ampm",
                rows=(
                    {"id": 1, "ts": "05/06/2026 02:30:00 PM"},
                    {"id": 2, "ts": "05/06/2026 12:05:00 AM"},
                    {"id": 3, "ts": "05/06/2026 13:00:00 PM"},
                ),
                rules=(
                    rule(
                        "ts",
                        LoadProblem.BAD_DATE,
                        LoadAction.REJECT,
                        5,
                        fmt="DD/MM/YYYY HH12:MI:SS AM",
                    ),
                ),
                expect_inserts=2,
                expect_rejects=1,
                expect_rows=(
                    (1, datetime(2026, 6, 5, 14, 30, 0)),
                    (2, datetime(2026, 6, 5, 0, 5, 0)),
                ),
            ),
            MatrixCase(
                name="t_ts_zone",
                rows=({"id": 1, "ts": "27/12/2026 14:05:00 +05:30"},),
                rules=(
                    rule(
                        "ts",
                        LoadProblem.BAD_DATE,
                        LoadAction.REJECT,
                        5,
                        fmt="DD/MM/YYYY HH24:MI:SS TZH:TZM",
                    ),
                ),
                expect_inserts=1,
                expect_rows=((1, datetime(2026, 12, 27, 8, 35, 0)),),
            ),
            MatrixCase(
                name="t_ts_sec",
                rows=({"id": 1, "ts": 1749133800}, {"id": 2, "ts": 999999999999999}),
                rules=(
                    rule("ts", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="EPOCH_SECONDS"),
                ),
                expect_inserts=1,
                expect_rejects=1,
                expect_rows=((1, datetime(2025, 6, 5, 14, 30, 0)),),
            ),
            MatrixCase(
                name="t_ts_ms",
                rows=({"id": 1, "ts": "1749133800000"},),
                rules=(rule("ts", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="EPOCH_MILLIS"),),
                expect_inserts=1,
                expect_rows=((1, datetime(2025, 6, 5, 14, 30, 0)),),
            ),
            MatrixCase(
                name="t_date_to_ts_fmt",
                rows=({"id": 1, "ts": date(2026, 6, 5)},),
                rules=(
                    rule(
                        "ts",
                        LoadProblem.BAD_DATE,
                        LoadAction.REJECT,
                        5,
                        fmt="DD/MM/YYYY HH24:MI:SS",
                    ),
                ),
                expect_inserts=1,
                expect_rows=((1, datetime(2026, 6, 5, 0, 0, 0)),),
            ),
            MatrixCase(
                name="t_ts_tz_no_fmt",
                rows=({"id": 1, "ts": "2026-12-27 14:05:00"},),
                rules=(rule("ts", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, tz="Asia/Kolkata"),),
                expect_inserts=1,
                expect_rows=((1, datetime(2026, 12, 27, 8, 35, 0)),),
            ),
            MatrixCase(
                name="t_ts_iso_offset",
                rows=(
                    {"id": 1, "ts": "2026-12-27T14:05:00+05:30"},
                    {"id": 2, "ts": "2026-12-27 14:05:00+05:30"},
                ),
                expect_inserts=2,
                expect_rows=(
                    (1, datetime(2026, 12, 27, 8, 35, 0)),
                    (2, datetime(2026, 12, 27, 8, 35, 0)),
                ),
            ),
        ),
    ),
)

_NUMBER_SECTION = (
    MatrixTable(
        suffix="",
        columns=(
            ("id", "BIGINT", "Y"),
            ("phone", "BIGINT", "Y"),
            ("amount", "DECIMAL(10, 2)", "Y"),
        ),
        cases=(
            MatrixCase(
                name="t_num_exp_int",
                rows=({"id": 1, "phone": "1e5", "amount": "10.00"},),
                expect_error="BAD_NUMBER",
            ),
            MatrixCase(
                name="t_num_exp_dec",
                rows=({"id": 1, "phone": "9876543210", "amount": "1e2"},),
                expect_error="BAD_NUMBER",
            ),
            MatrixCase(
                name="t_num_20digit",
                rows=({"id": 1, "phone": "12345678901234567890", "amount": "1.00"},),
                expect_error="BAD_NUMBER",
            ),
            MatrixCase(
                name="t_num_reject",
                rows=(
                    {"id": 1, "phone": "9876543210", "amount": "12.34"},
                    {"id": 2, "phone": "0044", "amount": "56.78"},
                    {"id": 3, "phone": "+91-98765-43210", "amount": "1.00"},
                    {"id": 4, "phone": "12345678901234567890", "amount": "2.00"},
                    {"id": 5, "phone": "9876543210", "amount": "1e2"},
                ),
                rules=(rule(None, LoadProblem.BAD_NUMBER, LoadAction.REJECT, 5),),
                expect_inserts=2,
                expect_rejects=3,
                expect_rows=((1, 9876543210, Decimal("12.34")), (2, 44, Decimal("56.78"))),
            ),
            MatrixCase(
                name="t_num_null",
                rows=({"id": 1, "phone": "12345678901234567890", "amount": "abc"},),
                rules=(rule(None, LoadProblem.BAD_NUMBER, LoadAction.SET_NULL, 5),),
                expect_inserts=1,
                expect_rows=((1, None, None),),
            ),
            MatrixCase(
                name="t_txt_nan_dec",
                rows=({"id": 1, "phone": "9876543210", "amount": "NaN"},),
                expect_error="BAD_NUMBER",
            ),
            MatrixCase(
                name="t_txt_neg_nan_dec",
                rows=({"id": 1, "phone": "9876543210", "amount": "-nan"},),
                expect_error="BAD_NUMBER",
            ),
            MatrixCase(
                name="t_txt_pos_inf_dec",
                rows=({"id": 1, "phone": "9876543210", "amount": "+Infinity"},),
                expect_error="BAD_NUMBER",
            ),
            MatrixCase(
                name="t_txt_neg_inf_dec",
                rows=({"id": 1, "phone": "9876543210", "amount": "-infinity"},),
                expect_error="BAD_NUMBER",
            ),
            MatrixCase(
                name="t_flt_nan_dec_fail",
                rows=({"id": 1, "phone": 10, "amount": TypedVal(float("nan"), DOUBLE_TYPE)},),
                expect_error="BAD_NUMBER",
            ),
            MatrixCase(
                name="t_flt_inf_int_fail",
                rows=(
                    {
                        "id": 1,
                        "phone": TypedVal(float("inf"), DOUBLE_TYPE),
                        "amount": TypedVal(Decimal("1.25"), "DECIMAL(10, 2)"),
                    },
                ),
                expect_error="BAD_NUMBER",
            ),
            MatrixCase(
                name="t_flt_nan_inf_reject",
                rows=(
                    {
                        "id": 1,
                        "phone": TypedVal(10.0, DOUBLE_TYPE),
                        "amount": TypedVal(1.5, DOUBLE_TYPE),
                    },
                    {
                        "id": 2,
                        "phone": TypedVal(float("nan"), DOUBLE_TYPE),
                        "amount": TypedVal(2.0, DOUBLE_TYPE),
                    },
                    {
                        "id": 3,
                        "phone": TypedVal(30.0, DOUBLE_TYPE),
                        "amount": TypedVal(float("nan"), DOUBLE_TYPE),
                    },
                    {
                        "id": 4,
                        "phone": TypedVal(float("-inf"), DOUBLE_TYPE),
                        "amount": TypedVal(4.0, DOUBLE_TYPE),
                    },
                    {
                        "id": 5,
                        "phone": TypedVal(50.0, DOUBLE_TYPE),
                        "amount": TypedVal(float("inf"), DOUBLE_TYPE),
                    },
                ),
                rules=(rule(None, LoadProblem.BAD_NUMBER, LoadAction.REJECT, 10),),
                expect_inserts=1,
                expect_rejects=4,
                expect_rows=((1, 10, Decimal("1.50")),),
            ),
        ),
    ),
    MatrixTable(
        suffix="_flt",
        columns=(("id", "BIGINT", "Y"), ("metric", DOUBLE_TYPE, "Y")),
        cases=(
            MatrixCase(
                name="t_flt_keep_nan_inf",
                rows=(
                    {"id": 1, "metric": TypedVal(float("nan"), DOUBLE_TYPE)},
                    {"id": 2, "metric": TypedVal(float("inf"), DOUBLE_TYPE)},
                    {"id": 3, "metric": TypedVal(float("-inf"), DOUBLE_TYPE)},
                ),
                expect_inserts=3,
                expect_rows=((1, float("nan")), (2, float("inf")), (3, float("-inf"))),
            ),
        ),
    ),
)

_BOOL_SRC = (
    {"id": 1, "flag": "true"},
    {"id": 2, "flag": "false"},
    {"id": 3, "flag": "maybe"},
)

_BOOLEAN_SECTION = (
    MatrixTable(
        suffix="",
        columns=(("id", "BIGINT", "Y"), ("flag", "BOOLEAN", "Y")),
        cases=(
            MatrixCase(name="t_bool_fail", rows=_BOOL_SRC, expect_error="BAD_VALUE"),
            MatrixCase(
                name="t_bool_reject",
                rows=_BOOL_SRC,
                rules=(rule("flag", LoadProblem.BAD_VALUE, LoadAction.REJECT, 5),),
                expect_inserts=2,
                expect_rejects=1,
                expect_rows=((1, True), (2, False)),
            ),
            MatrixCase(
                name="t_bool_null",
                rows=_BOOL_SRC,
                rules=(rule("flag", LoadProblem.BAD_VALUE, LoadAction.SET_NULL, 5),),
                expect_inserts=3,
                expect_rows=((1, True), (2, False), (3, None)),
            ),
        ),
    ),
)

_VC_SRC = (
    {
        "id": 1,
        "whole": TypedVal(Decimal("1.5"), "DECIMAL(10, 2)"),
        "amt": TypedVal(Decimal("1.239"), "DECIMAL(10, 3)"),
        "d": datetime(2026, 6, 5, 14, 30, 0),
    },
)

_VC_WIDE_FITS = (
    {
        "id": 1,
        "big": TypedVal(Decimal("123456789012345678901234"), "DECIMAL(38, 0)"),
        "amt": TypedVal(0.1, DOUBLE_TYPE),
    },
)

_VC_WIDE_ROUNDED = (
    {
        "id": 1,
        "big": TypedVal(Decimal("123456789012345678901234.5"), "DECIMAL(25, 1)"),
        "amt": TypedVal(0.1, DOUBLE_TYPE),
    },
)

_VC_FLOAT_CHG = (
    {
        "id": 1,
        "big": TypedVal(Decimal("123456789012345678901234"), "DECIMAL(38, 0)"),
        "amt": TypedVal(1.239, DOUBLE_TYPE),
    },
)

_VALUE_CHANGES_SECTION = (
    MatrixTable(
        suffix="",
        columns=(
            ("id", "BIGINT", "Y"),
            ("whole", "BIGINT", "Y"),
            ("amt", "DECIMAL(10, 2)", "Y"),
            ("d", "DATE", "Y"),
        ),
        cases=(
            MatrixCase(
                name="t_vc_load",
                rows=_VC_SRC,
                expect_inserts=1,
                expect_rows=((1, 2, Decimal("1.24"), date(2026, 6, 5)),),
            ),
            MatrixCase(
                name="t_vc_rej",
                rows=_VC_SRC,
                rules=(rule("whole", LoadProblem.VALUE_CHANGES, LoadAction.REJECT, 5),),
                expect_inserts=0,
                expect_rejects=1,
            ),
            MatrixCase(
                name="t_vc_fail",
                rows=_VC_SRC,
                rules=(rule("whole", LoadProblem.VALUE_CHANGES, LoadAction.FAIL),),
                expect_error="VALUE_CHANGES",
            ),
            MatrixCase(
                name="t_vc_oor",
                rows=(
                    {
                        "id": 1,
                        "whole": TypedVal(Decimal("99999999999999999999.5"), "DECIMAL(25, 1)"),
                        "amt": TypedVal(Decimal("1.00"), "DECIMAL(10, 2)"),
                        "d": date(2026, 6, 5),
                    },
                ),
                expect_error="BAD_NUMBER",
            ),
        ),
    ),
    MatrixTable(
        suffix="_wide",
        columns=(
            ("id", "BIGINT", "Y"),
            ("big", "DECIMAL(38, 0)", "Y"),
            ("amt", "DECIMAL(10, 2)", "Y"),
        ),
        cases=(
            MatrixCase(
                name="t_vc_wide_fit_reject",
                rows=_VC_WIDE_FITS,
                rules=(rule(None, LoadProblem.VALUE_CHANGES, LoadAction.REJECT, 5),),
                expect_inserts=1,
                expect_rows=((1, Decimal("123456789012345678901234"), Decimal("0.10")),),
            ),
            MatrixCase(
                name="t_vc_wide_fit_fail",
                rows=_VC_WIDE_FITS,
                rules=(rule(None, LoadProblem.VALUE_CHANGES, LoadAction.FAIL),),
                expect_inserts=1,
                expect_rows=((1, Decimal("123456789012345678901234"), Decimal("0.10")),),
            ),
            MatrixCase(
                name="t_vc_rw_load",
                rows=_VC_WIDE_ROUNDED,
                expect_inserts=1,
                expect_rows=((1, Decimal("123456789012345678901235"), Decimal("0.10")),),
            ),
            MatrixCase(
                name="t_vc_rw_rej",
                rows=_VC_WIDE_ROUNDED,
                rules=(rule("big", LoadProblem.VALUE_CHANGES, LoadAction.REJECT, 5),),
                expect_inserts=0,
                expect_rejects=1,
            ),
            MatrixCase(
                name="t_vc_rw_fail",
                rows=_VC_WIDE_ROUNDED,
                rules=(rule("big", LoadProblem.VALUE_CHANGES, LoadAction.FAIL),),
                expect_error="VALUE_CHANGES",
            ),
            MatrixCase(
                name="t_vc_fl_rej",
                rows=_VC_FLOAT_CHG,
                rules=(rule("amt", LoadProblem.VALUE_CHANGES, LoadAction.REJECT, 5),),
                expect_inserts=0,
                expect_rejects=1,
            ),
            MatrixCase(
                name="t_vc_fl_fail",
                rows=_VC_FLOAT_CHG,
                rules=(rule("amt", LoadProblem.VALUE_CHANGES, LoadAction.FAIL),),
                expect_error="VALUE_CHANGES",
            ),
        ),
    ),
)

SHARED_SECTIONS: tuple[tuple[str, tuple[MatrixTable, ...]], ...] = (
    ("text", _TEXT_SECTION),
    ("date", _DATE_SECTION),
    ("date_ext", _DATE_EXT_SECTION),
    ("timestamp", _TIMESTAMP_SECTION),
    ("number", _NUMBER_SECTION),
    ("boolean", _BOOLEAN_SECTION),
    ("value_changes", _VALUE_CHANGES_SECTION),
)
