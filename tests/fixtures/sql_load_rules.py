"""Shared value x type x rule matrix that runs unchanged on every local and cloud warehouse."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import HandlerError
from etl_craft.warehouse.connection import warehouse_dialect
from fixtures.load_rule_matrix import (
    SHARED_SECTIONS,
    MatrixTable,
    fetch_and_assert_rows,
    resolve_columns,
    rows_to_sql,
)
from fixtures.load_rule_matrix import rule as _rule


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
                    "UPDATE CFG_COLUMNS SET NULLABLE_FLAG = :n "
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


def _run_sql_section(w, target: str, tables: tuple[MatrixTable, ...]) -> None:
    """Execute one shared matrix section through managed OVERWRITE_TABLE SQL tasks."""
    dialect_key = warehouse_dialect(w.config).spec.key
    is_pg = dialect_key == "postgres"
    for table in tables:
        tbl = f"{target}{table.suffix}"
        cols = resolve_columns(table.columns, is_postgres=is_pg)
        col_names = tuple(c for c, _, _ in cols)
        try:
            _setup_declared(w, tbl, cols, "OVERWRITE_TABLE")
            params = {"SQL_ACTION": "OVERWRITE_TABLE", "TARGET_OBJECT": tbl}
            for case in table.cases:
                query = rows_to_sql(case.rows, col_names, is_postgres=is_pg)
                if case.expect_error is not None:
                    with pytest.raises(HandlerError, match=case.expect_error) as exc:
                        w.run(case.name, **params, SELECT_QUERY=query, load_rules=case.rules)
                    for part in case.expect_in_error:
                        assert part in str(exc.value), str(exc.value)
                else:
                    res = w.run(case.name, **params, SELECT_QUERY=query, load_rules=case.rules)
                    if case.expect_inserts is not None:
                        assert res.insert_count == case.expect_inserts, case.name
                    assert (res.reject_count or 0) == case.expect_rejects, case.name
                    if case.expect_rows is not None:
                        fetch_and_assert_rows(
                            w, tbl, col_names, case.expect_rows, dialect_key=dialect_key
                        )
        finally:
            if table.suffix:
                w.execute(f"DROP TABLE IF EXISTS {w.name(tbl)}")
                w.execute(f"DROP TABLE IF EXISTS {w.name(tbl + '__rejects')}")


def _make_sql_runner(tables: tuple[MatrixTable, ...]):
    def _runner(w, target: str) -> None:
        _run_sql_section(w, target, tables)

    return _runner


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
            text(f"SELECT id, EC_REJECT_REASON FROM {w.name(target + '__rejects')}")
        ).all()
    assert sorted(str(r[0]) for r in rej) == ["0044", "44"]
    assert all("DUPLICATE_KEY" in str(r[1]) for r in rej)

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
    """Two REJECT problems in NOT NULL / MERGE_KEY columns must REJECT, never FAIL."""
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
    src_key_first = (
        "SELECT 'not-a-num' AS id, 'not-a-date' AS d1, 'also-bad' AS d2 "
        "UNION ALL SELECT '1', '2026-06-05', '2026-06-06'"
    )
    res1 = w.run("t_multi_kf", **params, SELECT_QUERY=src_key_first, load_rules=rules)
    assert (res1.insert_count, res1.reject_count) == (1, 1)

    src_key_last = (
        "SELECT 'not-a-date' AS d1, 'also-bad' AS d2, 'not-a-num' AS id "
        "UNION ALL SELECT '2026-06-05', '2026-06-06', '2'"
    )
    res2 = w.run("t_multi_kl", **params, SELECT_QUERY=src_key_last, load_rules=rules)
    assert (res2.insert_count, res2.reject_count) == (1, 1)


MATRIX_SECTIONS = (
    *((name, _make_sql_runner(tables)) for name, tables in SHARED_SECTIONS),
    ("keys", _check_stored_key_normalization),
    ("multi_reject", _check_multi_reject_not_null_and_keys),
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
