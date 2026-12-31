"""Warehouse-dialect date, timestamp, epoch and timezone SQL builders for S7.CF load rules."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from etl_craft.core.date_formats import ParsedDateFormat, parse_date_format
from etl_craft.core.enums_load_rules import EpochFormat, LoadProblem
from etl_craft.core.errors import SqlGuardError
from etl_craft.core.load_rules import ColumnKind, ColumnTypeInfo, classify_type
from etl_craft.dialects.warehouse.base import WarehouseDialect
from etl_craft.dialects.warehouse.metadata import declared_type

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

_VALID_PG_TYPE_RE = re.compile(
    r"^[A-Za-z][A-Za-z0-9_]*(?: [A-Za-z][A-Za-z0-9_]*)*"
    r"(?:\(\s*[0-9]+(?:\s*,\s*[0-9]+)?\s*\))?"
    r"(?: [A-Za-z][A-Za-z0-9_]*)*$"
)


def validated_pg_cast_type(sql_type: str) -> str:
    """Validate a PostgreSQL type before passing it to pg_input_is_valid or dynamic SQL."""
    cleaned = re.sub(r"\s+", " ", sql_type.strip())
    info = classify_type(cleaned)
    if info.kind == ColumnKind.TEXT and info.max_length is not None:
        raise SqlGuardError(
            f"PostgreSQL cast check cannot validate bounded text length ({sql_type!r}); "
            "use CHAR_LENGTH instead"
        )
    if not _VALID_PG_TYPE_RE.fullmatch(cleaned):
        raise SqlGuardError(
            f"PostgreSQL type {sql_type!r} is not a validated scalar type name; "
            "declare a standard SQL type in columns.csv"
        )
    return cleaned


_ISO_DATE_RE = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
_ISO_TS_RE = (
    r"^[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"([T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?([Zz]|[+-][0-9]{2}:?[0-9]{2})?)?$"
)
_ISO_HAS_ZONE_RE = r".*([Zz]|[+-][0-9]{2}:?[0-9]{2})$"
_INT_RE = r"^[+-]?[0-9]+$"

# Year 0001-01-01T00:00:00Z through 9999-12-31T23:59:59Z across all five warehouses.
_EPOCH_SEC_MIN = -62135596800
_EPOCH_SEC_MAX = 253402300799
_EPOCH_MS_MIN = -62135596800000
_EPOCH_MS_MAX = 253402300799999

_PG_CAPTURES: dict[str, str] = {
    "YYYY": "[0-9]{4}",
    "YY": "[0-9]{2}",
    "MM": "[0-9]{2}",
    "MON": "[A-Za-z]{3}",
    "MONTH": "[A-Za-z]+",
    "DD": "[0-9]{2}",
    "HH24": "[0-9]{2}",
    "HH12": "[0-9]{2}",
    "HH": "[0-9]{2}",
    "MI": "[0-9]{2}",
    "SS": "[0-9]{2}",
    "FF6": "[0-9]{1,6}",
    "FF": "[0-9]{1,6}",
    "US": "[0-9]{1,6}",
    "FF3": "[0-9]{1,3}",
    "MS": "[0-9]{1,3}",
    "AM": "[AaPp][Mm]",
    "PM": "[AaPp][Mm]",
    "TZH": "[+-][0-9]{2}",
    "TZM": "[0-9]{2}",
}

_MONTH_CASE = (
    "CASE UPPER(SUBSTRING({g}, 1, 3)) "
    "WHEN 'JAN' THEN '01' WHEN 'FEB' THEN '02' WHEN 'MAR' THEN '03' "
    "WHEN 'APR' THEN '04' WHEN 'MAY' THEN '05' WHEN 'JUN' THEN '06' "
    "WHEN 'JUL' THEN '07' WHEN 'AUG' THEN '08' WHEN 'SEP' THEN '09' "
    "WHEN 'OCT' THEN '10' WHEN 'NOV' THEN '11' WHEN 'DEC' THEN '12' "
    "ELSE '99' END"
)


def _family(dialect: WarehouseDialect) -> str:
    name = (dialect.sqlglot_dialect or "").lower()
    for fam in ("postgres", "duckdb", "trino", "snowflake", "databricks"):
        if fam in name:
            return fam
    return name


def _as_text(dialect: WarehouseDialect, expr: str) -> str:
    return f"CAST({expr} AS {dialect.string_type})"


def _regex(dialect: WarehouseDialect, text_expr: str, pattern: str) -> str:
    fam = _family(dialect)
    escaped = pattern.replace("'", "''")
    if fam == "postgres":
        return f"({text_expr} ~ '{escaped}')"
    if fam == "duckdb":
        return f"regexp_full_match({text_expr}, '{escaped}')"
    if fam == "trino":
        return f"regexp_like({text_expr}, '{escaped}')"
    if fam == "snowflake":
        return f"REGEXP_LIKE({text_expr}, '{escaped.replace(chr(92), chr(92) * 2)}')"
    if fam == "databricks":
        return f"({text_expr} RLIKE '{escaped.replace(chr(92), chr(92) * 2)}')"
    return f"regexp_like({text_expr}, '{escaped}')"


def _safe_valid(
    dialect: WarehouseDialect, expr: str, sql_type: str, conn: Connection | None = None
) -> str:
    fam = _family(dialect)
    if fam == "postgres":
        lit = validated_pg_cast_type(sql_type)
        fn = dialect.input_validity_function(conn) or "pg_input_is_valid"
        return f"{fn}({_as_text(dialect, expr)}, '{lit}')"
    if fam == "snowflake":
        return f"TRY_CAST({_as_text(dialect, expr)} AS {sql_type}) IS NOT NULL"
    return f"{dialect.safe_cast}({expr} AS {sql_type}) IS NOT NULL"


def _safe_cast(
    dialect: WarehouseDialect, expr: str, sql_type: str, conn: Connection | None = None
) -> str:
    fam = _family(dialect)
    if fam == "postgres":
        txt = _as_text(dialect, expr)
        lit = validated_pg_cast_type(sql_type)
        fn = dialect.input_validity_function(conn) or "pg_input_is_valid"
        return f"CASE WHEN {fn}({txt}, '{lit}') THEN CAST({txt} AS {lit}) END"
    if fam == "snowflake":
        return f"TRY_CAST({_as_text(dialect, expr)} AS {sql_type})"
    return f"{dialect.safe_cast}({expr} AS {sql_type})"


def apply_tz(dialect: WarehouseDialect, ts_expr: str, tz: str, with_tz: bool) -> str:
    """Attach IANA ``tz`` to a naive timestamp; convert to UTC when ``with_tz`` is False."""
    tz_lit = tz.replace("'", "''")
    fam = _family(dialect)
    if fam == "postgres":
        zoned = f"((CAST({ts_expr} AS TIMESTAMP WITHOUT TIME ZONE)) AT TIME ZONE '{tz_lit}')"
        return (
            zoned
            if with_tz
            else f"CAST(({zoned}) AT TIME ZONE 'UTC' AS TIMESTAMP WITHOUT TIME ZONE)"
        )
    if fam == "duckdb":
        zoned = f"(CAST({ts_expr} AS TIMESTAMP) AT TIME ZONE '{tz_lit}')"
        return zoned if with_tz else f"CAST(({zoned}) AT TIME ZONE 'UTC' AS TIMESTAMP)"
    if fam == "trino":
        zoned = f"with_timezone(CAST({ts_expr} AS TIMESTAMP(6)), '{tz_lit}')"
        return zoned if with_tz else f"CAST(at_timezone({zoned}, 'UTC') AS TIMESTAMP(6))"
    if fam == "snowflake":
        utc_ntz = f"CONVERT_TIMEZONE('{tz_lit}', 'UTC', CAST({ts_expr} AS TIMESTAMP_NTZ))"
        return f"CAST({utc_ntz} AS TIMESTAMP_TZ)" if with_tz else utc_ntz
    if fam == "databricks":
        return f"to_utc_timestamp(CAST({ts_expr} AS TIMESTAMP), '{tz_lit}')"
    return ts_expr


def _to_utc_ntz(dialect: WarehouseDialect, tz_expr: str, raw_type: str) -> str:
    """Convert a timezone-aware timestamp expression to UTC naive TIMESTAMP."""
    fam = _family(dialect)
    if fam == "postgres":
        return f"CAST(({tz_expr}) AT TIME ZONE 'UTC' AS {raw_type})"
    if fam == "duckdb":
        return f"CAST(({tz_expr}) AT TIME ZONE 'UTC' AS {raw_type})"
    if fam == "trino":
        return f"CAST(at_timezone({tz_expr}, 'UTC') AS {raw_type})"
    if fam == "snowflake":
        return f"CAST(CONVERT_TIMEZONE('UTC', {tz_expr}) AS {raw_type})"
    return f"CAST({tz_expr} AS {raw_type})"


def _normalize_yy(fam: str, val: str, is_date: bool) -> str:
    """Standardize two-digit year YY to RR pivot (00-49 -> 2000-2049, 50-99 -> 1950-1999)."""
    if fam == "snowflake":
        return (
            f"CASE WHEN YEAR({val}) < 50 THEN DATEADD(year, 2000, {val}) "
            f"WHEN YEAR({val}) < 100 THEN DATEADD(year, 1900, {val}) ELSE {val} END"
        )
    if fam == "duckdb":
        return (
            f"CASE WHEN EXTRACT(YEAR FROM {val}) >= 2050 "
            f"THEN {val} - INTERVAL 100 YEAR ELSE {val} END"
        )
    if fam == "trino":
        return (
            f"CASE WHEN EXTRACT(YEAR FROM {val}) >= 2050 "
            f"THEN date_add('year', -100, {val}) ELSE {val} END"
        )
    if fam == "databricks":
        shifted = f"add_months({val}, -1200)" if is_date else f"({val} - INTERVAL 100 YEARS)"
        return f"CASE WHEN YEAR({val}) >= 2050 THEN {shifted} ELSE {val} END"
    return val


def _pg_capture_groups(text_expr: str, parsed: ParsedDateFormat) -> tuple[str, dict[str, str]]:
    cap_parts: list[str] = []
    groups: dict[str, str] = {}
    idx = 0
    for is_tok, text in parsed.parts:
        if is_tok:
            idx += 1
            groups[text] = f"(regexp_match({text_expr}, '{{cap_re}}'))[{idx}]"
            cap_parts.append(f"({_PG_CAPTURES[text]})")
        else:
            cap_parts.append(re.escape(text))
    cap_re = ("^" + "".join(cap_parts) + "$").replace("'", "''")
    resolved = {k: v.format(cap_re=cap_re) for k, v in groups.items()}
    return cap_re, resolved


def _pg_iso_date_part(g: dict[str, str]) -> str:
    if "YYYY" in g:
        year = g["YYYY"]
    elif "YY" in g:
        yy = g["YY"]
        year = f"CASE WHEN CAST({yy} AS INT) >= 50 THEN '19' || {yy} ELSE '20' || {yy} END"
    else:
        year = "'1970'"
    if "MM" in g:
        month = g["MM"]
    elif "MON" in g:
        month = _MONTH_CASE.format(g=g["MON"])
    elif "MONTH" in g:
        month = _MONTH_CASE.format(g=g["MONTH"])
    else:
        month = "'01'"
    day = g.get("DD", "'01'")
    return f"(({year}) || '-' || ({month}) || '-' || ({day}))"


def _pg_iso_time_part(g: dict[str, str], parsed: ParsedDateFormat) -> str:
    if "HH24" in g:
        hour = g["HH24"]
    elif "HH" in g:
        hour = g["HH"]
    elif "HH12" in g:
        hh = g["HH12"]
        ampm = g.get("AM") or g.get("PM")
        if ampm:
            hour = (
                f"CASE WHEN CAST({hh} AS INT) < 1 OR CAST({hh} AS INT) > 12 THEN '99' "
                f"WHEN UPPER({ampm}) = 'AM' AND {hh} = '12' THEN '00' "
                f"WHEN UPPER({ampm}) = 'PM' AND {hh} <> '12' "
                f"THEN LPAD(CAST(CAST({hh} AS INT) + 12 AS VARCHAR), 2, '0') "
                f"ELSE {hh} END"
            )
        else:
            hour = hh
    else:
        hour = "'00'"
    mi = g.get("MI", "'00'")
    ss = g.get("SS", "'00'")
    frac_tok = next((t for t in ("FF6", "FF", "US", "FF3", "MS") if t in g), None)
    frac = f" || '.' || {g[frac_tok]}" if frac_tok else ""
    tz = ""
    if "TZH" in g:
        tz = f" || {g['TZH']} || ':' || {g['TZM']}" if "TZM" in g else f" || {g['TZH']} || ':00'"
    elif parsed.has_zone:
        tz = " || '+00:00'"
    return f"(' ' || ({hour}) || ':' || ({mi}) || ':' || ({ss}){frac}{tz})"


def _pg_date_expr(
    dialect: WarehouseDialect,
    text_expr: str,
    parsed: ParsedDateFormat,
    time_zone: str | None,
    target_info: ColumnTypeInfo,
    conn: Connection | None = None,
) -> tuple[str, str]:
    """Validate and parse any formatted date/timestamp on PostgreSQL without ever raising."""
    rgx = parsed.regex().replace("'", "''")
    _, g = _pg_capture_groups(text_expr, parsed)
    date_part = _pg_iso_date_part(g)
    if target_info.kind == ColumnKind.DATE and not parsed.has_time:
        iso_expr = date_part
        pg_type = "date"
    else:
        iso_expr = f"({date_part} || {_pg_iso_time_part(g, parsed)})"
        pg_type = "timestamptz" if parsed.has_zone else "timestamp"
    fn = dialect.input_validity_function(conn) or "pg_input_is_valid"
    valid = f"({text_expr} ~ '{rgx}' AND {fn}({iso_expr}, '{validated_pg_cast_type(pg_type)}'))"
    if target_info.kind == ColumnKind.DATE:
        conv = f"CAST({iso_expr} AS DATE)"
    elif parsed.has_zone:
        tz_val = f"CAST({iso_expr} AS TIMESTAMPTZ)"
        conv = tz_val if target_info.with_tz else _to_utc_ntz(dialect, tz_val, target_info.stored)
    elif time_zone:
        conv = apply_tz(
            dialect,
            f"CAST({iso_expr} AS TIMESTAMP WITHOUT TIME ZONE)",
            time_zone,
            target_info.with_tz,
        )
    else:
        conv = f"CAST({iso_expr} AS {target_info.stored})"
    return valid, f"CASE WHEN {valid} THEN {conv} END"


def _epoch_ts_expr(fam: str, epoch: EpochFormat, num: str) -> str:
    if epoch == EpochFormat.EPOCH_SECONDS:
        return {
            "postgres": f"TO_TIMESTAMP(CAST({num} AS DOUBLE PRECISION))",
            "duckdb": f"TO_TIMESTAMP({num})",
            "trino": f"FROM_UNIXTIME({num})",
            "snowflake": f"TO_TIMESTAMP_TZ({num}, 0)",
        }.get(fam, f"TIMESTAMP_SECONDS({num})")
    return {
        "postgres": f"TO_TIMESTAMP(CAST({num} AS DOUBLE PRECISION) / 1000.0)",
        "duckdb": f"EPOCH_MS({num})",
        "trino": f"FROM_UNIXTIME(CAST({num} AS DOUBLE) / 1000.0)",
        "snowflake": f"TO_TIMESTAMP_TZ({num}, 3)",
    }.get(fam, f"TIMESTAMP_MILLIS({num})")


def _epoch_date_expr(fam: str, ts: str, time_zone: str | None) -> str:
    if not time_zone:
        return f"CAST({ts} AS DATE)"
    tz_lit = time_zone.replace("'", "''")
    return {
        "postgres": f"CAST(({ts}) AT TIME ZONE '{tz_lit}' AS DATE)",
        "duckdb": f"CAST(({ts}) AT TIME ZONE '{tz_lit}' AS DATE)",
        "trino": f"CAST(at_timezone({ts}, '{tz_lit}') AS DATE)",
        "snowflake": f"CAST(CONVERT_TIMEZONE('{tz_lit}', {ts}) AS DATE)",
    }.get(fam, f"CAST(from_utc_timestamp({ts}, '{tz_lit}') AS DATE)")


def _epoch_expr(
    dialect: WarehouseDialect,
    col: str,
    epoch: EpochFormat,
    target_info: ColumnTypeInfo,
    time_zone: str | None,
    conn: Connection | None = None,
) -> tuple[str, str]:
    lo, hi = (
        (_EPOCH_SEC_MIN, _EPOCH_SEC_MAX)
        if epoch == EpochFormat.EPOCH_SECONDS
        else (_EPOCH_MS_MIN, _EPOCH_MS_MAX)
    )
    txt = _as_text(dialect, col)
    num = _safe_cast(dialect, txt, "BIGINT", conn)
    valid = (
        f"({_regex(dialect, txt, _INT_RE)} AND {_safe_valid(dialect, txt, 'BIGINT', conn)} "
        f"AND {num} BETWEEN {lo} AND {hi})"
    )
    fam = _family(dialect)
    ts = _epoch_ts_expr(fam, epoch, num)
    if target_info.kind == ColumnKind.DATE:
        conv = _epoch_date_expr(fam, ts, time_zone)
    elif not target_info.with_tz:
        conv = _to_utc_ntz(dialect, ts, target_info.stored)
    else:
        conv = f"CAST({ts} AS {target_info.stored})"
    return valid, f"CASE WHEN {valid} THEN {conv} END"


def _parsed_pattern_raw(
    fam: str, txt: str, parsed: ParsedDateFormat, target_info: ColumnTypeInfo
) -> str:
    if fam == "trino" and parsed.has_zone:
        joda_fmt = parsed.translate("databricks").replace("XXX", "ZZ").replace("'", "''")
        return f"TRY(parse_datetime({txt}, '{joda_fmt}'))"
    fmt = parsed.translate(fam).replace("'", "''")
    if fam == "duckdb":
        return f"TRY_STRPTIME({txt}, '{fmt}')"
    if fam == "trino":
        return f"TRY(DATE_PARSE({txt}, '{fmt}'))"
    if fam == "snowflake":
        fn = (
            "TRY_TO_DATE"
            if target_info.kind == ColumnKind.DATE
            else "TRY_TO_TIMESTAMP_TZ"
            if parsed.has_zone
            else "TRY_TO_TIMESTAMP_NTZ"
        )
        return f"{fn}({txt}, '{fmt}')"
    fn = "try_to_date" if target_info.kind == ColumnKind.DATE else "try_to_timestamp"
    return f"{fn}({txt}, '{fmt}')"


def _formatted_date_expr(
    dialect: WarehouseDialect,
    col: str,
    date_format: str,
    time_zone: str | None,
    target_info: ColumnTypeInfo,
    conn: Connection | None = None,
) -> tuple[str, str]:
    parsed = parse_date_format(date_format, col)
    if parsed.epoch is not None:
        return _epoch_expr(dialect, col, parsed.epoch, target_info, time_zone, conn)
    fam = _family(dialect)
    txt = _as_text(dialect, col)
    if fam == "postgres":
        return _pg_date_expr(dialect, txt, parsed, time_zone, target_info, conn)
    rgx_ok = _regex(dialect, txt, parsed.regex())
    parsed_val = _parsed_pattern_raw(fam, txt, parsed, target_info)
    valid = f"({rgx_ok} AND {parsed_val} IS NOT NULL)"
    val = (
        _normalize_yy(fam, parsed_val, target_info.kind == ColumnKind.DATE)
        if parsed.has_yy
        else parsed_val
    )
    if target_info.kind == ColumnKind.DATE:
        conv = val if fam in {"snowflake", "databricks"} else f"CAST({val} AS DATE)"
    elif parsed.has_zone:
        conv = (
            f"CAST({val} AS {target_info.stored})"
            if target_info.with_tz
            else _to_utc_ntz(dialect, val, target_info.stored)
        )
    elif time_zone:
        conv = apply_tz(dialect, val, time_zone, target_info.with_tz)
    else:
        conv = f"CAST({val} AS {target_info.stored})"
    return valid, f"CASE WHEN {valid} THEN {conv} END"


def _iso_ts_expr(
    dialect: WarehouseDialect,
    txt: str,
    target_info: ColumnTypeInfo,
    time_zone: str | None,
    conn: Connection | None = None,
) -> tuple[str, str]:
    """Parse ISO 8601 text (with T or space, with or without offset) into TIMESTAMP."""
    fam = _family(dialect)
    has_zone = _regex(dialect, txt, _ISO_HAS_ZONE_RE)
    if fam == "trino":
        iso_t = f"REPLACE({txt}, ' ', 'T')"
        iso_sp = f"REPLACE({txt}, 'T', ' ')"
        zoned_raw = f"TRY(from_iso8601_timestamp_nanos({iso_t}))"
        naive_raw = f"TRY_CAST({iso_sp} AS TIMESTAMP(6))"
        zoned_ok = f"({zoned_raw} IS NOT NULL)"
        naive_ok = f"({naive_raw} IS NOT NULL)"
        zoned_out = (
            f"CAST({zoned_raw} AS {target_info.stored})"
            if target_info.with_tz
            else _to_utc_ntz(dialect, zoned_raw, target_info.stored)
        )
        naive_out = (
            apply_tz(dialect, naive_raw, time_zone, target_info.with_tz)
            if time_zone
            else f"CAST({naive_raw} AS {target_info.stored})"
        )
    else:
        tz_type = (
            "TIMESTAMP_TZ"
            if fam == "snowflake"
            else "TIMESTAMP"
            if fam == "databricks"
            else "TIMESTAMPTZ"
        )
        ntz_type = "TIMESTAMP_NTZ" if fam == "snowflake" else "TIMESTAMP"
        zoned_ok = _safe_valid(dialect, txt, tz_type, conn)
        naive_ok = _safe_valid(dialect, txt, ntz_type, conn)
        zoned_raw = _safe_cast(dialect, txt, tz_type, conn)
        naive_raw = _safe_cast(dialect, txt, ntz_type, conn)
        zoned_out = (
            f"CAST({zoned_raw} AS {target_info.stored})"
            if target_info.with_tz
            else _to_utc_ntz(dialect, zoned_raw, target_info.stored)
        )
        naive_out = (
            apply_tz(dialect, naive_raw, time_zone, target_info.with_tz)
            if time_zone
            else f"CAST({naive_raw} AS {target_info.stored})"
        )
    valid = (
        f"({_regex(dialect, txt, _ISO_TS_RE)} AND "
        f"CASE WHEN {has_zone} THEN {zoned_ok} ELSE {naive_ok} END)"
    )
    conv = f"CASE WHEN NOT {valid} THEN NULL WHEN {has_zone} THEN {zoned_out} ELSE {naive_out} END"
    return valid, conv


@dataclass(frozen=True)
class DatePlanOptions:
    """Options controlling date/timestamp parsing in ``build_date_plan``."""

    date_format: str | None = None
    time_zone: str | None = None
    check_value_changes: bool = False
    conn: Connection | None = None


def build_date_plan(
    dialect: WarehouseDialect,
    col: str,
    target_info: ColumnTypeInfo,
    source_info: ColumnTypeInfo,
    opts: DatePlanOptions,
    non_empty: str,
) -> tuple[dict[LoadProblem, tuple[str, str]], str]:
    """Build load-rule problem predicates and cast expression for DATE/TIMESTAMP columns."""
    conn = opts.conn
    date_format = opts.date_format
    time_zone = opts.time_zone
    check_value_changes = opts.check_value_changes
    txt = _as_text(dialect, col)
    problems: dict[LoadProblem, tuple[str, str]] = {}
    # Defect 3: a source value that is already a DATE or TIMESTAMP is never re-parsed as text.
    if source_info.kind == target_info.kind:
        return problems, col
    if source_info.kind == ColumnKind.DATE and target_info.kind == ColumnKind.TIMESTAMP:
        return problems, f"CAST({col} AS {target_info.stored})"
    if source_info.kind == ColumnKind.TIMESTAMP and target_info.kind == ColumnKind.DATE:
        if check_value_changes:
            problems[LoadProblem.VALUE_CHANGES] = (
                f"({col} IS NOT NULL AND CAST(CAST({col} AS DATE) AS {source_info.raw}) <> {col})",
                "VALUE_CHANGES: DATE column drops non-zero time",
            )
        return problems, f"CAST({col} AS DATE)"
    if date_format is not None:
        ok_cond, conv = _formatted_date_expr(
            dialect, col, date_format, time_zone, target_info, conn
        )
        problems[LoadProblem.BAD_DATE] = (
            f"({non_empty} AND NOT ({ok_cond}))",
            f"BAD_DATE: does not match {date_format}",
        )
        return problems, conv
    if target_info.kind == ColumnKind.DATE:
        d_sub = f"SUBSTRING({txt}, 1, 10)"
        iso_date_ok = (
            f"({_regex(dialect, txt, _ISO_DATE_RE)} AND {_safe_valid(dialect, txt, 'DATE', conn)})"
        )
        stored = declared_type(dialect, "TIMESTAMP") or "TIMESTAMP"
        instant = ColumnTypeInfo("TIMESTAMP", ColumnKind.TIMESTAMP, stored=stored)
        ts_ok, ts_conv = _iso_ts_expr(dialect, txt, instant, time_zone, conn)
        iso_ts_ok = f"({ts_ok} AND {_safe_valid(dialect, d_sub, 'DATE', conn)})"
        problems[LoadProblem.BAD_DATE] = (
            f"({non_empty} AND NOT ({iso_date_ok} OR {iso_ts_ok}))",
            "BAD_DATE: expected ISO 8601 date (YYYY-MM-DD)",
        )
        d_cast = _safe_cast(dialect, txt, "DATE", conn)
        sub_cast = _safe_cast(dialect, d_sub, "DATE", conn)
        valid_expr = f"CASE WHEN {iso_date_ok} THEN {d_cast} WHEN {iso_ts_ok} THEN {sub_cast} END"
        if check_value_changes:
            problems[LoadProblem.VALUE_CHANGES] = (
                f"({non_empty} AND {iso_ts_ok} AND NOT {iso_date_ok} "
                f"AND {ts_conv} <> CAST({sub_cast} AS TIMESTAMP))",
                "VALUE_CHANGES: DATE column drops non-zero time",
            )
        return problems, valid_expr
    iso_ok, conv = _iso_ts_expr(dialect, txt, target_info, time_zone, conn)
    problems[LoadProblem.BAD_DATE] = (
        f"({non_empty} AND NOT ({iso_ok}))",
        f"BAD_DATE: expected ISO 8601 timestamp for {target_info.raw}",
    )
    return problems, conv
