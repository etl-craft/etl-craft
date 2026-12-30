"""Shared value x type x rule matrix that runs unchanged on every local and cloud warehouse."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text

from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import HandlerError
from etl_craft.core.load_rules import LoadRule, RowLimit


def _rule(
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


def _setup_declared(w, target: str, columns: list[tuple[str, str, str]], writer: str) -> None:
    """Declare ``columns`` in CFG_COLUMNS with types/nullability and create via SETUP_TABLE."""
    from etl_craft.core.text import qualify
    from fixtures.metadata import add_source_column

    qualified = qualify(
        target if "." in target else f"{w.schema}.{target}",
        w.catalog,
    )
    with w.engine_db.begin() as conn:
        for position, (col_name, data_type, is_null) in enumerate(columns, start=1):
            add_source_column(conn, qualified, col_name, data_type, position)
            conn.execute(
                text(
                    "UPDATE CFG_COLUMNS SET IS_NULLABLE = :n "
                    "WHERE lower(COLUMN_NAME) = lower(:c) AND TABLE_ID = ("
                    "  SELECT TABLE_ID FROM CFG_TABLES "
                    "  WHERE lower(SCHEMA_NAME) = lower(:s) AND lower(TABLE_NAME) = lower(:t)"
                    ")"
                ),
                {
                    "n": is_null,
                    "c": col_name,
                    "s": qualified.split(".")[-2],
                    "t": qualified.split(".")[-1],
                },
            )
    w.run(f"setup_{target}", SQL_ACTION="SETUP_TABLE", TARGET_OBJECT=target, SETUP_FOR=writer)


def _norm_dt(val: object) -> datetime:
    assert isinstance(val, datetime)
    return val.astimezone(UTC).replace(tzinfo=None) if val.tzinfo is not None else val


def _check_merge_diagnosis(w, target: str) -> None:
    """No-rule SCD1_MERGE and SCD2_MERGE diagnose TEXT_TOO_LONG and NULL_VALUE natively."""
    for kind in ("SCD1_MERGE", "SCD2_MERGE"):
        tbl = f"{target}_{kind.lower()}"
        try:
            _setup_declared(
                w,
                tbl,
                [("id", "BIGINT", "N"), ("city", "VARCHAR(5)", "N")],
                kind,
            )
            params = {
                "SQL_ACTION": kind,
                "TARGET_OBJECT": tbl,
                "MERGE_KEY": "id",
                "MERGE_COMPARE_COLUMNS": "city",
            }
            # 1. TEXT_TOO_LONG without rules: names column, problem, value, and remedy
            with pytest.raises(
                HandlerError,
                match=r"(?is)TEXT_TOO_LONG.*city|city.*TEXT_TOO_LONG",
            ) as exc_len:
                w.run(
                    f"m_len_{kind.lower()}",
                    **params,
                    SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, 'Bengaluru' AS city",
                )
            msg_len = str(exc_len.value)
            assert "Bengaluru" in msg_len and "load_rules.csv" in msg_len, msg_len

            # 2. NULL_VALUE in a NOT NULL column without rules: names column, problem, and remedy
            with pytest.raises(
                HandlerError,
                match=r"(?is)NULL_VALUE.*city|city.*NULL_VALUE",
            ) as exc_null:
                w.run(
                    f"m_null_{kind.lower()}",
                    **params,
                    SELECT_QUERY=(
                        "SELECT CAST(1 AS BIGINT) AS id, CAST(NULL AS VARCHAR(5)) AS city"
                    ),
                )
            assert "load_rules.csv" in str(exc_null.value), str(exc_null.value)
        finally:
            w.execute(f"DROP TABLE IF EXISTS {w.name(tbl)}")
            w.execute(f"DROP TABLE IF EXISTS {w.name(tbl + '__rejects')}")


def _check_text_matrix(w, target: str) -> None:
    _setup_declared(
        w,
        target,
        [("id", "BIGINT", "Y"), ("code", "VARCHAR(5)", "Y"), ("note", "VARCHAR(10)", "Y")],
        "OVERWRITE_TABLE",
    )
    params = {"SQL_ACTION": "OVERWRITE_TABLE", "TARGET_OBJECT": target}

    # Defect 7: No rule -> EVERY warehouse (including PostgreSQL and Snowflake!) reports
    # TEXT_TOO_LONG naming the column ('code') and the offending value ('Bengaluru').
    with pytest.raises(HandlerError, match=r"(?is)TEXT_TOO_LONG.*code|code.*TEXT_TOO_LONG") as exc:
        w.run(
            "t_text_fail",
            **params,
            SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, 'Bengaluru' AS code, 'ok' AS note",
        )
    assert "Bengaluru" in str(exc.value), str(exc.value)

    # TEXT_TOO_LONG=TRIM + EMPTY_TEXT=SET_NULL
    source = (
        "SELECT CAST(1 AS BIGINT) AS id, 'Bengaluru' AS code, '' AS note "
        "UNION ALL SELECT 2, 'Pune', 'hi'"
    )
    res = w.run(
        "t_text_trim",
        **params,
        SELECT_QUERY=source,
        load_rules=(
            _rule("code", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, 5),
            _rule("note", LoadProblem.EMPTY_TEXT, LoadAction.SET_NULL, 5),
        ),
    )
    assert res.insert_count == 2
    rows = sorted(w.rows(f"SELECT id, code, note FROM {w.name(target)}"))
    assert rows == [(1, "Benga", None), (2, "Pune", "hi")], f"got {rows!r}"

    # TEXT_TOO_LONG=REJECT + EMPTY_TEXT=REJECT (and REJECT beats TRIM on row 1)
    res2 = w.run(
        "t_text_reject",
        **params,
        SELECT_QUERY=source,
        load_rules=(
            _rule("code", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, 5),
            _rule("note", LoadProblem.EMPTY_TEXT, LoadAction.REJECT, 5),
        ),
    )
    assert res2.reject_count == 1
    assert sorted(w.rows(f"SELECT id, code, note FROM {w.name(target)}")) == [(2, "Pune", "hi")]

    # TEXT_TOO_LONG=REJECT alone
    res3 = w.run(
        "t_text_rej_only",
        **params,
        SELECT_QUERY=source,
        load_rules=(_rule("code", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 5),),
    )
    assert res3.reject_count == 1
    assert sorted(w.rows(f"SELECT id, code, note FROM {w.name(target)}")) == [(2, "Pune", "hi")]

    # EMPTY_TEXT=FAIL on named text column
    with pytest.raises(HandlerError, match="EMPTY_TEXT"):
        w.run(
            "t_text_empty_fail",
            **params,
            SELECT_QUERY=source,
            load_rules=(
                _rule("code", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, 5),
                _rule("note", LoadProblem.EMPTY_TEXT, LoadAction.FAIL),
            ),
        )


def _check_date_matrix(w, target: str) -> None:
    _setup_declared(
        w,
        target,
        [("id", "BIGINT", "Y"), ("d", "DATE", "Y")],
        "OVERWRITE_TABLE",
    )
    params = {"SQL_ACTION": "OVERWRITE_TABLE", "TARGET_OBJECT": target}

    # No rule: '05/06/2026' MUST FAIL even on PostgreSQL and Snowflake (ISO 8601 only)
    with pytest.raises(HandlerError, match="BAD_DATE"):
        w.run(
            "t_date_iso_fail",
            **params,
            SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '05/06/2026' AS d",
        )

    # ISO 8601 loads with no rule
    res_iso = w.run(
        "t_date_iso_ok",
        **params,
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '2026-06-05' AS d",
    )
    assert res_iso.insert_count == 1
    assert w.rows(f"SELECT id, d FROM {w.name(target)}") == [(1, date(2026, 6, 5))]

    # Custom DATE_FORMAT='DD/MM/YYYY' with REJECT on invalid calendar date '31/02/2026'
    src = (
        "SELECT CAST(1 AS BIGINT) AS id, '05/06/2026' AS d "
        "UNION ALL SELECT 2, '31/02/2026' "
        "UNION ALL SELECT 3, 'not-a-date'"
    )
    res_fmt = w.run(
        "t_date_fmt",
        **params,
        SELECT_QUERY=src,
        load_rules=(_rule("d", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YYYY"),),
    )
    assert (res_fmt.insert_count, res_fmt.reject_count) == (1, 2)
    assert w.rows(f"SELECT id, d FROM {w.name(target)}") == [(1, date(2026, 6, 5))]

    # SET_NULL on invalid date
    res_null = w.run(
        "t_date_null",
        **params,
        SELECT_QUERY=src,
        load_rules=(_rule("d", LoadProblem.BAD_DATE, LoadAction.SET_NULL, 5, fmt="DD/MM/YYYY"),),
    )
    assert res_null.insert_count == 3
    assert sorted(w.rows(f"SELECT id, d FROM {w.name(target)}")) == [
        (1, date(2026, 6, 5)),
        (2, None),
        (3, None),
    ]

    # EMPTY_TEXT on DATE: FAIL (default), REJECT, SET_NULL
    with pytest.raises(HandlerError, match="EMPTY_TEXT"):
        w.run(
            "t_date_empty_fail",
            **params,
            SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '' AS d",
        )
    res_emp = w.run(
        "t_date_empty_null",
        **params,
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '' AS d",
        load_rules=(_rule("d", LoadProblem.EMPTY_TEXT, LoadAction.SET_NULL, 5),),
    )
    assert res_emp.insert_count == 1
    assert w.rows(f"SELECT id, d FROM {w.name(target)}") == [(1, None)]


def _check_date_extended(w, target: str) -> None:
    """Defects 2 & 3: YY century, MON/MONTH, invalid calendar dates, DATE<->TIMESTAMP with fmt."""
    _setup_declared(
        w,
        target,
        [("id", "BIGINT", "Y"), ("d", "DATE", "Y")],
        "OVERWRITE_TABLE",
    )
    params = {"SQL_ACTION": "OVERWRITE_TABLE", "TARGET_OBJECT": target}

    # Defect 2: DD/MM/YY with valid ('05/06/26' -> 2026, '05/06/99' -> 1999) and invalid '31/02/26'
    src_yy = (
        "SELECT CAST(1 AS BIGINT) AS id, '05/06/26' AS d "
        "UNION ALL SELECT 2, '05/06/99' "
        "UNION ALL SELECT 3, '31/02/26'"
    )
    res_yy = w.run(
        "t_date_yy",
        **params,
        SELECT_QUERY=src_yy,
        load_rules=(_rule("d", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YY"),),
    )
    assert (res_yy.insert_count, res_yy.reject_count) == (2, 1)
    assert sorted(w.rows(f"SELECT id, d FROM {w.name(target)}")) == [
        (1, date(2026, 6, 5)),
        (2, date(1999, 6, 5)),
    ]

    # Defect 2: DD-MON-YYYY with valid '05-JUN-2026' and invalid '31-FEB-2026'
    src_mon = "SELECT CAST(1 AS BIGINT) AS id, '05-JUN-2026' AS d UNION ALL SELECT 2, '31-FEB-2026'"
    res_mon = w.run(
        "t_date_mon",
        **params,
        SELECT_QUERY=src_mon,
        load_rules=(_rule("d", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD-MON-YYYY"),),
    )
    assert (res_mon.insert_count, res_mon.reject_count) == (1, 1)
    assert w.rows(f"SELECT id, d FROM {w.name(target)}") == [(1, date(2026, 6, 5))]

    # Defect 2: DD-MONTH-YYYY with valid '05-June-2026' and invalid '31-February-2026'
    src_month = (
        "SELECT CAST(1 AS BIGINT) AS id, '05-June-2026' AS d UNION ALL SELECT 2, '31-February-2026'"
    )
    res_month = w.run(
        "t_date_month",
        **params,
        SELECT_QUERY=src_month,
        load_rules=(_rule("d", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD-MONTH-YYYY"),),
    )
    assert (res_month.insert_count, res_month.reject_count) == (1, 1)
    assert w.rows(f"SELECT id, d FROM {w.name(target)}") == [(1, date(2026, 6, 5))]

    # Defect 3: source already DATE with DATE_FORMAT set -> NOT cast to text or rejected
    res_typed = w.run(
        "t_date_already_typed",
        **params,
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, DATE '2026-06-05' AS d",
        load_rules=(_rule("d", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YYYY"),),
    )
    assert (res_typed.insert_count, res_typed.reject_count) == (1, 0)
    assert w.rows(f"SELECT id, d FROM {w.name(target)}") == [(1, date(2026, 6, 5))]

    # Defect 3: source already TIMESTAMP into DATE with DATE_FORMAT set -> loads date
    res_ts_to_d = w.run(
        "t_ts_to_date_with_fmt",
        **params,
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, TIMESTAMP '2026-06-05 14:30:00' AS d",
        load_rules=(_rule("d", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YYYY"),),
    )
    assert (res_ts_to_d.insert_count, res_ts_to_d.reject_count) == (1, 0)
    assert w.rows(f"SELECT id, d FROM {w.name(target)}") == [(1, date(2026, 6, 5))]


def _check_timestamp_matrix(w, target: str) -> None:
    _setup_declared(
        w,
        target,
        [("id", "BIGINT", "Y"), ("ts", "TIMESTAMP", "Y")],
        "OVERWRITE_TABLE",
    )
    params = {"SQL_ACTION": "OVERWRITE_TABLE", "TARGET_OBJECT": target}

    # Custom timestamp format
    res = w.run(
        "t_ts_fmt",
        **params,
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '05/06/2026 14:30:00' AS ts",
        load_rules=(
            _rule("ts", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YYYY HH24:MI:SS"),
        ),
    )
    assert res.insert_count == 1
    row = w.rows(f"SELECT id, ts FROM {w.name(target)}")[0]
    assert row[0] == 1 and _norm_dt(row[1]) == datetime(2026, 6, 5, 14, 30, 0)

    # Defect 2: HH12 with AM/PM + invalid hour '13:00:00 PM'
    src_ampm = (
        "SELECT CAST(1 AS BIGINT) AS id, '05/06/2026 02:30:00 PM' AS ts "
        "UNION ALL SELECT 2, '05/06/2026 12:05:00 AM' "
        "UNION ALL SELECT 3, '05/06/2026 13:00:00 PM'"
    )
    res_ampm = w.run(
        "t_ts_ampm",
        **params,
        SELECT_QUERY=src_ampm,
        load_rules=(
            _rule("ts", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YYYY HH12:MI:SS AM"),
        ),
    )
    assert (res_ampm.insert_count, res_ampm.reject_count) == (2, 1)
    ampm_rows = sorted(
        (r[0], _norm_dt(r[1])) for r in w.rows(f"SELECT id, ts FROM {w.name(target)}")
    )
    assert ampm_rows == [
        (1, datetime(2026, 6, 5, 14, 30, 0)),
        (2, datetime(2026, 6, 5, 0, 5, 0)),
    ], ampm_rows

    # Defect 2: formatted timestamp with explicit zone TZH:TZM -> converted to UTC
    res_zone = w.run(
        "t_ts_zone",
        **params,
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '27/12/2026 14:05:00 +05:30' AS ts",
        load_rules=(
            _rule(
                "ts",
                LoadProblem.BAD_DATE,
                LoadAction.REJECT,
                5,
                fmt="DD/MM/YYYY HH24:MI:SS TZH:TZM",
            ),
        ),
    )
    assert res_zone.insert_count == 1
    row_zone = w.rows(f"SELECT id, ts FROM {w.name(target)}")[0]
    assert _norm_dt(row_zone[1]) == datetime(2026, 12, 27, 8, 35, 0), row_zone

    # Defect 2: EPOCH_SECONDS (numeric source + out-of-range epoch rejected cleanly)
    src_ep = (
        "SELECT CAST(1 AS BIGINT) AS id, CAST(1749133800 AS BIGINT) AS ts "
        "UNION ALL SELECT 2, CAST(999999999999999 AS BIGINT)"
    )
    res_sec = w.run(
        "t_ts_sec",
        **params,
        SELECT_QUERY=src_ep,
        load_rules=(_rule("ts", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="EPOCH_SECONDS"),),
    )
    assert (res_sec.insert_count, res_sec.reject_count) == (1, 1)
    row_sec = w.rows(f"SELECT id, ts FROM {w.name(target)}")[0]
    assert _norm_dt(row_sec[1]) == datetime(2025, 6, 5, 14, 30, 0)

    # EPOCH_MILLIS
    res_ms = w.run(
        "t_ts_ms",
        **params,
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '1749133800000' AS ts",
        load_rules=(_rule("ts", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="EPOCH_MILLIS"),),
    )
    assert res_ms.insert_count == 1
    row_ms = w.rows(f"SELECT id, ts FROM {w.name(target)}")[0]
    assert _norm_dt(row_ms[1]) == datetime(2025, 6, 5, 14, 30, 0)

    # Defect 3: DATE -> TIMESTAMP with DATE_FORMAT set is NOT cast to text or rejected
    res_d_to_ts = w.run(
        "t_date_to_ts_fmt",
        **params,
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, DATE '2026-06-05' AS ts",
        load_rules=(
            _rule("ts", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YYYY HH24:MI:SS"),
        ),
    )
    assert (res_d_to_ts.insert_count, res_d_to_ts.reject_count) == (1, 0)
    assert _norm_dt(w.rows(f"SELECT id, ts FROM {w.name(target)}")[0][1]) == datetime(
        2026, 6, 5, 0, 0
    )

    # Defect 4: TIME_ZONE without DATE_FORMAT applies to ISO text naming no zone
    res_tz = w.run(
        "t_ts_tz_no_fmt",
        **params,
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '2026-12-27 14:05:00' AS ts",
        load_rules=(_rule("ts", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, tz="Asia/Kolkata"),),
    )
    assert res_tz.insert_count == 1
    row_tz = w.rows(f"SELECT id, ts FROM {w.name(target)}")[0]
    assert _norm_dt(row_tz[1]) == datetime(2026, 12, 27, 8, 35, 0), row_tz

    # Defect 5: ISO text with offset (both T and space) into naive TIMESTAMP -> UTC 08:35
    src_iso_off = (
        "SELECT CAST(1 AS BIGINT) AS id, '2026-12-27T14:05:00+05:30' AS ts "
        "UNION ALL SELECT 2, '2026-12-27 14:05:00+05:30'"
    )
    res_off = w.run("t_ts_iso_offset", **params, SELECT_QUERY=src_iso_off)
    assert res_off.insert_count == 2
    off_rows = sorted(
        (r[0], _norm_dt(r[1])) for r in w.rows(f"SELECT id, ts FROM {w.name(target)}")
    )
    assert off_rows == [
        (1, datetime(2026, 12, 27, 8, 35, 0)),
        (2, datetime(2026, 12, 27, 8, 35, 0)),
    ], off_rows


def _check_number_matrix(w, target: str) -> None:
    _setup_declared(
        w,
        target,
        [("id", "BIGINT", "Y"), ("phone", "BIGINT", "Y"), ("amount", "DECIMAL(10, 2)", "Y")],
        "OVERWRITE_TABLE",
    )
    params = {"SQL_ACTION": "OVERWRITE_TABLE", "TARGET_OBJECT": target}

    # No rule: exponent '1e5' in BIGINT fails
    with pytest.raises(HandlerError, match="BAD_NUMBER"):
        w.run(
            "t_num_exp_int",
            **params,
            SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '1e5' AS phone, '10.00' AS amount",
        )

    # No rule: exponent '1e2' in DECIMAL fails
    with pytest.raises(HandlerError, match="BAD_NUMBER"):
        w.run(
            "t_num_exp_dec",
            **params,
            SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '9876543210' AS phone, '1e2' AS amount",
        )

    # No rule: 20-digit number overflowing BIGINT fails even on Snowflake
    with pytest.raises(HandlerError, match="BAD_NUMBER"):
        w.run(
            "t_num_20digit",
            **params,
            SELECT_QUERY=(
                "SELECT CAST(1 AS BIGINT) AS id, '12345678901234567890' AS phone, '1.00' AS amount"
            ),
        )

    # Mixed valid phone, formatted phone, 20-digit overflow, exponent -> REJECT bad ones
    src = (
        "SELECT CAST(1 AS BIGINT) AS id, '9876543210' AS phone, '12.34' AS amount "
        "UNION ALL SELECT 2, '0044', '56.78' "
        "UNION ALL SELECT 3, '+91-98765-43210', '1.00' "
        "UNION ALL SELECT 4, '12345678901234567890', '2.00' "
        "UNION ALL SELECT 5, '9876543210', '1e2'"
    )
    res = w.run(
        "t_num_reject",
        **params,
        SELECT_QUERY=src,
        load_rules=(_rule(None, LoadProblem.BAD_NUMBER, LoadAction.REJECT, 5),),
    )
    assert (res.insert_count, res.reject_count) == (2, 3)
    rows = sorted(w.rows(f"SELECT id, phone, amount FROM {w.name(target)}"))
    assert rows == [(1, 9876543210, Decimal("12.34")), (2, 44, Decimal("56.78"))]

    # SET_NULL on 20-digit overflow
    res_null = w.run(
        "t_num_null",
        **params,
        SELECT_QUERY=(
            "SELECT CAST(1 AS BIGINT) AS id, '12345678901234567890' AS phone, 'abc' AS amount"
        ),
        load_rules=(_rule(None, LoadProblem.BAD_NUMBER, LoadAction.SET_NULL, 5),),
    )
    assert res_null.insert_count == 1
    assert w.rows(f"SELECT id, phone, amount FROM {w.name(target)}") == [(1, None, None)]


def _check_boolean_matrix(w, target: str) -> None:
    _setup_declared(
        w,
        target,
        [("id", "BIGINT", "Y"), ("flag", "BOOLEAN", "Y")],
        "OVERWRITE_TABLE",
    )
    params = {"SQL_ACTION": "OVERWRITE_TABLE", "TARGET_OBJECT": target}
    src = (
        "SELECT CAST(1 AS BIGINT) AS id, 'true' AS flag "
        "UNION ALL SELECT 2, 'false' "
        "UNION ALL SELECT 3, 'maybe'"
    )
    # BAD_VALUE: FAIL (default), REJECT, SET_NULL
    with pytest.raises(HandlerError, match="BAD_VALUE"):
        w.run("t_bool_fail", **params, SELECT_QUERY=src)
    res = w.run(
        "t_bool_reject",
        **params,
        SELECT_QUERY=src,
        load_rules=(_rule("flag", LoadProblem.BAD_VALUE, LoadAction.REJECT, 5),),
    )
    assert (res.insert_count, res.reject_count) == (2, 1)
    assert sorted(w.rows(f"SELECT id, flag FROM {w.name(target)}")) == [(1, True), (2, False)]

    res_null = w.run(
        "t_bool_null",
        **params,
        SELECT_QUERY=src,
        load_rules=(_rule("flag", LoadProblem.BAD_VALUE, LoadAction.SET_NULL, 5),),
    )
    assert res_null.insert_count == 3
    assert sorted(w.rows(f"SELECT id, flag FROM {w.name(target)}")) == [
        (1, True),
        (2, False),
        (3, None),
    ]


def _check_stored_key_normalization(w, target: str) -> None:
    """'0044' and '44' are the same BIGINT merge key -> DUPLICATE_KEY; NULL_KEY FAIL & REJECT."""
    _setup_declared(
        w,
        target,
        [("id", "BIGINT", "N"), ("label", "VARCHAR(10)", "Y")],
        "SCD1_MERGE",
    )
    params = {
        "SQL_ACTION": "SCD1_MERGE",
        "TARGET_OBJECT": target,
        "MERGE_KEY": "id",
        "MERGE_COMPARE_COLUMNS": "label",
    }
    src_dup = (
        "SELECT '0044' AS id, 'first' AS label "
        "UNION ALL SELECT '44', 'second' "
        "UNION ALL SELECT '99', 'unique'"
    )
    # DUPLICATE_KEY: FAIL (default) and REJECT
    with pytest.raises(HandlerError, match="DUPLICATE_KEY"):
        w.run("t_key_dup_fail", **params, SELECT_QUERY=src_dup)
    res = w.run(
        "t_key_norm",
        **params,
        SELECT_QUERY=src_dup,
        load_rules=(_rule(None, LoadProblem.DUPLICATE_KEY, LoadAction.REJECT, 5),),
    )
    assert (res.insert_count, res.reject_count) == (1, 2)
    assert w.rows(f"SELECT id, label FROM {w.name(target)}") == [(99, "unique")]
    with w.warehouse.connect() as conn:
        rej = conn.execute(
            text(f"SELECT id, REJECT_REASON FROM {w.name(target + '__rejects')}")
        ).all()
    assert sorted(str(r[0]) for r in rej) == ["0044", "44"]
    assert all("DUPLICATE_KEY" in str(r[1]) for r in rej)

    # NULL_KEY: FAIL (default) and REJECT
    src_null_key = (
        "SELECT CAST(NULL AS BIGINT) AS id, 'bad' AS label "
        "UNION ALL SELECT CAST(100 AS BIGINT), 'good'"
    )
    with pytest.raises(HandlerError, match="NULL_KEY"):
        w.run("t_null_key_fail", **params, SELECT_QUERY=src_null_key)
    res_nk = w.run(
        "t_null_key_rej",
        **params,
        SELECT_QUERY=src_null_key,
        load_rules=(_rule(None, LoadProblem.NULL_KEY, LoadAction.REJECT, 5),),
    )
    assert (res_nk.insert_count, res_nk.reject_count) == (1, 1)


def _check_multi_reject_not_null_and_keys(w, target: str) -> None:
    """Defect 1: two REJECT problems in two NOT NULL / MERGE_KEY columns must REJECT, never FAIL."""
    _setup_declared(
        w,
        target,
        [
            ("d1", "DATE", "N"),
            ("id", "BIGINT", "N"),
            ("d2", "DATE", "N"),
        ],
        "SCD1_MERGE",
    )
    params = {
        "SQL_ACTION": "SCD1_MERGE",
        "TARGET_OBJECT": target,
        "MERGE_KEY": "id",
        "MERGE_COMPARE_COLUMNS": "d1|d2",
    }
    rules = (
        _rule(None, LoadProblem.BAD_DATE, LoadAction.REJECT, 5),
        _rule(None, LoadProblem.BAD_NUMBER, LoadAction.REJECT, 5),
    )
    # Key first in SELECT: bad id + bad d1 + bad d2 -> must REJECT (not NULL_VALUE/NULL_KEY FAIL)
    src_key_first = (
        "SELECT 'not-a-num' AS id, 'not-a-date' AS d1, 'also-bad' AS d2 "
        "UNION ALL SELECT '1', '2026-06-05', '2026-06-06'"
    )
    res1 = w.run("t_multi_kf", **params, SELECT_QUERY=src_key_first, load_rules=rules)
    assert (res1.insert_count, res1.reject_count) == (1, 1)

    # Key last in SELECT: bad d1 + bad d2 + bad id -> must REJECT (not NULL_KEY FAIL)
    src_key_last = (
        "SELECT 'not-a-date' AS d1, 'also-bad' AS d2, 'not-a-num' AS id "
        "UNION ALL SELECT '2026-06-05', '2026-06-06', '2'"
    )
    res2 = w.run("t_multi_kl", **params, SELECT_QUERY=src_key_last, load_rules=rules)
    assert (res2.insert_count, res2.reject_count) == (1, 1)


def _check_value_changes_matrix(w, target: str) -> None:
    """Defect 6 + VALUE_CHANGES (LOAD, REJECT, FAIL): 1.5 into BIGINT, 0044, 1.239, TS->DATE."""
    _setup_declared(
        w,
        target,
        [
            ("id", "BIGINT", "Y"),
            ("whole", "BIGINT", "Y"),
            ("amt", "DECIMAL(10, 2)", "Y"),
            ("d", "DATE", "Y"),
        ],
        "OVERWRITE_TABLE",
    )
    params = {"SQL_ACTION": "OVERWRITE_TABLE", "TARGET_OBJECT": target}

    # Defect 6: DECIMAL 1.5 into BIGINT -> default LOAD rounds to 2 everywhere!
    src_dec_int = (
        "SELECT CAST(1 AS BIGINT) AS id, CAST(1.5 AS DECIMAL(10, 2)) AS whole, "
        "CAST(1.239 AS DECIMAL(10, 3)) AS amt, TIMESTAMP '2026-06-05 14:30:00' AS d"
    )
    res_load = w.run("t_vc_load", **params, SELECT_QUERY=src_dec_int)
    assert res_load.insert_count == 1
    assert w.rows(f"SELECT id, whole, amt, d FROM {w.name(target)}") == [
        (1, 2, Decimal("1.24"), date(2026, 6, 5))
    ]

    # VALUE_CHANGES=REJECT rejects 1.5 into BIGINT
    res_rej = w.run(
        "t_vc_rej",
        **params,
        SELECT_QUERY=src_dec_int,
        load_rules=(_rule("whole", LoadProblem.VALUE_CHANGES, LoadAction.REJECT, 5),),
    )
    assert (res_rej.insert_count, res_rej.reject_count) == (0, 1)

    # VALUE_CHANGES=FAIL fails on 1.5 into BIGINT
    with pytest.raises(HandlerError, match="VALUE_CHANGES"):
        w.run(
            "t_vc_fail",
            **params,
            SELECT_QUERY=src_dec_int,
            load_rules=(_rule("whole", LoadProblem.VALUE_CHANGES, LoadAction.FAIL),),
        )

    # Out-of-range decimal into BIGINT stays BAD_NUMBER (not VALUE_CHANGES)
    with pytest.raises(HandlerError, match="BAD_NUMBER"):
        w.run(
            "t_vc_oor",
            **params,
            SELECT_QUERY=(
                "SELECT CAST(1 AS BIGINT) AS id, "
                "CAST(99999999999999999999.5 AS DECIMAL(25, 1)) AS whole, "
                "CAST(1.00 AS DECIMAL(10, 2)) AS amt, DATE '2026-06-05' AS d"
            ),
        )

    # Wide DECIMAL(38, 0) (fits vs rounded) and float sources (0.1 no change; 1.239 changes)
    wide_target = f"{target}_wide"
    try:
        _setup_declared(
            w,
            wide_target,
            [
                ("id", "BIGINT", "Y"),
                ("big", "DECIMAL(38, 0)", "Y"),
                ("amt", "DECIMAL(10, 2)", "Y"),
            ],
            "OVERWRITE_TABLE",
        )
        wide_params = {"SQL_ACTION": "OVERWRITE_TABLE", "TARGET_OBJECT": wide_target}
        from etl_craft.warehouse.connection import warehouse_dialect

        dbl = "DOUBLE PRECISION" if warehouse_dialect(w.config).spec.key == "postgres" else "DOUBLE"
        # Wide decimal that fits + float 0.1 (neither changes value -> passes REJECT and FAIL)
        src_fits = (
            "SELECT CAST(1 AS BIGINT) AS id, "
            "CAST('123456789012345678901234' AS DECIMAL(38, 0)) AS big, "
            f"CAST(0.1 AS {dbl}) AS amt"
        )
        for act, lim in ((LoadAction.REJECT, 5), (LoadAction.FAIL, None)):
            res_fit = w.run(
                f"t_vc_wide_fit_{act.value.lower()}",
                **wide_params,
                SELECT_QUERY=src_fits,
                load_rules=(_rule(None, LoadProblem.VALUE_CHANGES, act, lim),),
            )
            assert res_fit.insert_count == 1
            assert (res_fit.reject_count or 0) == 0
            assert w.rows(f"SELECT id, big, amt FROM {w.name(wide_target)}") == [
                (1, Decimal("123456789012345678901234"), Decimal("0.10"))
            ]

        # Wide decimal rounded (123456789012345678901234.5 -> DECIMAL(38,0)) & float 1.239
        src_rounded_wide = (
            "SELECT CAST(1 AS BIGINT) AS id, "
            "CAST('123456789012345678901234.5' AS DECIMAL(25, 1)) AS big, "
            f"CAST(0.1 AS {dbl}) AS amt"
        )
        res_rw_load = w.run("t_vc_rw_load", **wide_params, SELECT_QUERY=src_rounded_wide)
        assert res_rw_load.insert_count == 1
        assert w.rows(f"SELECT big FROM {w.name(wide_target)}")[0][0] == Decimal(
            "123456789012345678901235"
        )
        res_rw_rej = w.run(
            "t_vc_rw_rej",
            **wide_params,
            SELECT_QUERY=src_rounded_wide,
            load_rules=(_rule("big", LoadProblem.VALUE_CHANGES, LoadAction.REJECT, 5),),
        )
        assert (res_rw_rej.insert_count, res_rw_rej.reject_count) == (0, 1)
        with pytest.raises(HandlerError, match="VALUE_CHANGES"):
            w.run(
                "t_vc_rw_fail",
                **wide_params,
                SELECT_QUERY=src_rounded_wide,
                load_rules=(_rule("big", LoadProblem.VALUE_CHANGES, LoadAction.FAIL),),
            )

        src_float_chg = (
            "SELECT CAST(1 AS BIGINT) AS id, "
            "CAST('123456789012345678901234' AS DECIMAL(38, 0)) AS big, "
            f"CAST(1.239 AS {dbl}) AS amt"
        )
        res_fl_rej = w.run(
            "t_vc_fl_rej",
            **wide_params,
            SELECT_QUERY=src_float_chg,
            load_rules=(_rule("amt", LoadProblem.VALUE_CHANGES, LoadAction.REJECT, 5),),
        )
        assert (res_fl_rej.insert_count, res_fl_rej.reject_count) == (0, 1)
        with pytest.raises(HandlerError, match="VALUE_CHANGES"):
            w.run(
                "t_vc_fl_fail",
                **wide_params,
                SELECT_QUERY=src_float_chg,
                load_rules=(_rule("amt", LoadProblem.VALUE_CHANGES, LoadAction.FAIL),),
            )
    finally:
        w.execute(f"DROP TABLE IF EXISTS {w.name(wide_target)}")
        w.execute(f"DROP TABLE IF EXISTS {w.name(wide_target + '__rejects')}")


MATRIX_SECTIONS = (
    ("text", _check_text_matrix),
    ("date", _check_date_matrix),
    ("date_ext", _check_date_extended),
    ("timestamp", _check_timestamp_matrix),
    ("number", _check_number_matrix),
    ("boolean", _check_boolean_matrix),
    ("keys", _check_stored_key_normalization),
    ("multi_reject", _check_multi_reject_not_null_and_keys),
    ("value_changes", _check_value_changes_matrix),
    ("merge_diagnosis", _check_merge_diagnosis),
)


def check_load_rules_matrix(w, prefix: str) -> None:
    """Run every section of the shared (value, type, rule, expected) matrix on warehouse ``w``."""
    for name, check in MATRIX_SECTIONS:
        target = f"{prefix}_{name}"
        try:
            check(w, target)
        finally:
            w.execute(f"DROP TABLE IF EXISTS {w.name(target)}")
            w.execute(f"DROP TABLE IF EXISTS {w.name(target + '__rejects')}")
