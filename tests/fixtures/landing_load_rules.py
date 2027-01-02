"""Shared load-rule matrix and landing-specific cases run through ``task.replace_landing``."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text

from etl_craft.core.enums import Handler
from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import EtlCraftError, SqlGuardError
from etl_craft.core.landing import LandingStats
from etl_craft.core.load_rules import LoadRule, LoadRuleCount
from etl_craft.handlers.python_scripts import script_task
from etl_craft.handlers.registry import task_store
from etl_craft.warehouse.connection import warehouse_dialect
from fixtures.load_rule_matrix import (
    SHARED_SECTIONS,
    MatrixTable,
    fetch_and_assert_rows,
    resolve_columns,
    unwrap_py_rows,
)
from fixtures.sql_load_rules import _rule, _setup_declared


def _prepare_landing(
    w,
    target: str,
    columns: list[tuple[str, str, str]],
    *,
    rules: tuple[LoadRule, ...] = (),
    task_code: str = "land_task",
    extra_params: dict[str, str] | None = None,
    setup: bool = True,
    stats: LandingStats | None = None,
):
    """Create a declared landing table + Python ScriptTask bound to ``rules``."""
    if setup:
        _setup_declared(w, target, columns, "APPEND_TABLE")
    params = {"TARGET_OBJECT": w.name(target), "SCRIPT_KIND": "INGESTION", **(extra_params or {})}
    context = replace(w.task(task_code, **params), handler=Handler.PYTHON)
    with w.engine_db.begin() as conn:
        conn.execute(
            text("UPDATE CFG_TASKS SET TASK_TYPE='PYTHON' WHERE TASK_ID=:id"),
            {"id": context.task_id},
        )
        conn.execute(
            text("DELETE FROM CFG_LOAD_RULES WHERE TASK_ID=:id"),
            {"id": context.task_id},
        )
        for rule in rules:
            conn.execute(
                text(
                    "INSERT INTO CFG_LOAD_RULES (PIPELINE_ID, TASK_ID, COLUMN_NAME, PROBLEM, "
                    "ACTION, ROW_LIMIT, DATE_FORMAT, TIMEZONE, ACTIVE_FLAG) "
                    "VALUES (:pid, :t, :c, :p, :a, :l, :f, :z, 'Y')"
                ),
                {
                    "pid": context.pipeline_id,
                    "t": context.task_id,
                    "c": rule.column_name or "",
                    "p": rule.problem.value,
                    "a": rule.action.value,
                    "l": str(rule.row_limit) if rule.row_limit is not None else None,
                    "f": rule.date_format,
                    "z": rule.time_zone,
                },
            )
    return (
        script_task(context, task_store(context, w.engine_db), None, {}, landing_stats=stats),
        context,
    )


def _run_landing_section(w, target: str, tables: tuple[MatrixTable, ...]) -> None:
    """Execute one shared matrix section through ``task.replace_landing``."""
    dialect_key = warehouse_dialect(w.config).spec.key
    is_pg = dialect_key == "postgres"
    for table in tables:
        tbl = f"{target}{table.suffix}"
        cols = resolve_columns(table.columns, is_postgres=is_pg)
        col_names = tuple(c for c, _, _ in cols)
        try:
            _setup_declared(w, tbl, cols, "APPEND_TABLE")
            for case in table.cases:
                stats = LandingStats()
                task, _ = _prepare_landing(
                    w,
                    tbl,
                    cols,
                    rules=case.rules,
                    task_code=f"land_{tbl}",
                    setup=False,
                    stats=stats,
                )
                py_rows = unwrap_py_rows(case.rows)
                if case.expect_error is not None:
                    with pytest.raises(EtlCraftError, match=case.expect_error) as exc:
                        task.replace_landing(iter(py_rows))
                    for part in case.expect_in_error:
                        assert part in str(exc.value), str(exc.value)
                else:
                    landed = task.replace_landing(iter(py_rows))
                    if case.expect_inserts is not None:
                        assert landed == case.expect_inserts, case.name
                    assert (stats.rejected() or 0) == case.expect_rejects, case.name
                    if case.expect_rows is not None:
                        fetch_and_assert_rows(
                            w, tbl, col_names, case.expect_rows, dialect_key=dialect_key
                        )
        finally:
            if table.suffix:
                w.execute(f"DROP TABLE IF EXISTS {w.name(tbl)}")
                w.execute(f"DROP TABLE IF EXISTS {w.name(tbl + '__rejects')}")


def _make_landing_runner(tables: tuple[MatrixTable, ...]):
    def _runner(w, target: str) -> None:
        _run_landing_section(w, target, tables)

    return _runner


def _check_landing_python_objects(w, target: str) -> None:
    """Landing-specific Python-object cases: mixed date/datetime+text, float 1e16, counts."""
    cols = [
        ("id", "BIGINT", "N"),
        ("city", "VARCHAR(5)", "Y"),
        ("dt", "DATE", "Y"),
        ("ts", "TIMESTAMP", "Y"),
        ("phone", "BIGINT", "Y"),
    ]
    # No-rule too-long text names column, row number, and length without an extra warehouse query
    task_fail, _ = _prepare_landing(w, target, cols, task_code="land_pyobj_fail")
    with pytest.raises(SqlGuardError) as caught:
        task_fail.replace_landing(
            iter(
                [
                    {"id": 1, "city": "Pune", "dt": None, "ts": None, "phone": 1},
                    {"id": 2, "city": "Bengaluru", "dt": None, "ts": None, "phone": 2},
                ]
            )
        )
    msg = str(caught.value)
    assert "TEXT_TOO_LONG" in msg and "city" in msg and "row 2" in msg and "9" in msg

    # Mixed native date/datetime + formatted text in the same column, float 1e16 vs text '1e16',
    # plus TRIM and SET_NULL count recording.
    stats = LandingStats()
    task, _ = _prepare_landing(
        w,
        target,
        cols,
        rules=(
            _rule("city", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, 5),
            _rule("dt", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YYYY"),
            _rule(
                "ts",
                LoadProblem.BAD_DATE,
                LoadAction.SET_NULL,
                5,
                fmt="DD/MM/YYYY HH24:MI:SS",
                tz="Asia/Kolkata",
            ),
            _rule("phone", LoadProblem.BAD_NUMBER, LoadAction.REJECT, 5),
        ),
        task_code="land_pyobj_mix",
        setup=False,
        stats=stats,
    )
    rows = [
        {
            "id": 1,
            "city": "Bengaluru",
            "dt": date(2026, 6, 5),
            "ts": datetime(2026, 6, 5, 8, 35, 0),
            "phone": 1e16,
        },
        {
            "id": 2,
            "city": "Pune",
            "dt": "15/06/2026",
            "ts": "15/06/2026 14:05:00",
            "phone": Decimal("919876543210"),
        },
        {
            "id": 3,
            "city": "Goa",
            "dt": "31/02/2026",
            "ts": "15/06/2026 14:05:00",
            "phone": 10,
        },
        {
            "id": 4,
            "city": "Goa",
            "dt": "16/06/2026",
            "ts": "not-a-timestamp",
            "phone": 20,
        },
        {
            "id": 5,
            "city": "Goa",
            "dt": "16/06/2026",
            "ts": "16/06/2026 14:05:00",
            "phone": "1e16",
        },
    ]
    assert task.replace_landing(iter(rows)) == 3
    got = sorted(w.rows(f"SELECT id, city, dt, ts, phone FROM {w.name(target)}"))
    assert got[0][:3] == (1, "Benga", date(2026, 6, 5)) and got[0][4] == 10**16
    assert got[1][:3] == (2, "Pune", date(2026, 6, 15))
    assert got[1][3].hour == 8 and got[1][3].minute == 35 and got[1][4] == 919876543210
    assert got[2] == (4, "Goa", date(2026, 6, 16), None, 20)
    assert stats.counts() == (
        LoadRuleCount("city", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, 1),
        LoadRuleCount("dt", LoadProblem.BAD_DATE, LoadAction.REJECT, 1),
        LoadRuleCount("phone", LoadProblem.BAD_NUMBER, LoadAction.REJECT, 1),
        LoadRuleCount("ts", LoadProblem.BAD_DATE, LoadAction.SET_NULL, 1),
    )


LANDING_MATRIX_SECTIONS = [
    *((name, _make_landing_runner(tables)) for name, tables in SHARED_SECTIONS),
    ("python_objects", _check_landing_python_objects),
]


def check_landing_fan_out_and_evolution(w, target: str) -> None:
    """Two fan_out items rejecting, later-run replacement, over-limit isolation, old __rejects."""
    from etl_craft.core.landing import current_item

    cols = [("id", "BIGINT", "N"), ("city", "VARCHAR(5)", "Y")]
    rules = (_rule("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 1),)
    stats1 = LandingStats()
    task, _ = _prepare_landing(w, target, cols, rules=rules, task_code="land_fanout", stats=stats1)

    # Pre-create an old-style __rejects table WITHOUT EC_LANDING_TASK_ID or EC_ITEM_KEY
    w.execute(
        f"CREATE TABLE {w.name(target)}__rejects AS "
        "SELECT CAST('1' AS VARCHAR(50)) AS id, CAST('x' AS VARCHAR(50)) AS city, "
        "CAST(1 AS BIGINT) AS EC_PIPELINE_RUN_ID, CAST(1 AS BIGINT) AS EC_PIPELINE_ID, "
        "CAST(1 AS BIGINT) AS EC_TASK_RUN_ID, CURRENT_TIMESTAMP AS EC_CREATED_AT, "
        "CAST('old' AS VARCHAR(50)) AS EC_UPDATED_BY, CAST('old' AS VARCHAR(50)) AS "
        "EC_REJECT_REASON, "
        "CAST('city' AS VARCHAR(50)) AS EC_REJECT_COLUMN WHERE 1=0"
    )

    # Item A and Item B both reject 1 row; Item B must NOT wipe Item A's rejects
    tok_a = current_item.set((task.task_run_id, "item_a"))
    try:
        assert (
            task.replace_landing(
                iter([{"id": 1, "city": "Pune"}, {"id": 2, "city": "Bengaluru"}]),
                item_key="item_a",
            )
            == 1
        )
    finally:
        current_item.reset(tok_a)

    tok_b = current_item.set((task.task_run_id, "item_b"))
    try:
        assert (
            task.replace_landing(
                iter([{"id": 3, "city": "Goa"}, {"id": 4, "city": "Hyderabad"}]),
                item_key="item_b",
            )
            == 1
        )
    finally:
        current_item.reset(tok_b)

    rej_rows = sorted(w.rows(f"SELECT EC_ITEM_KEY, city FROM {w.name(target)}__rejects"))
    assert rej_rows == [("item_a", "Bengaluru"), ("item_b", "Hyderabad")]
    assert stats1.counts() == (
        LoadRuleCount("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 2),
    )
    assert stats1.rejected() == 2

    # Repeated file in a LATER run replaces ONLY item_a's rejects
    w.new_run()
    stats2 = LandingStats()
    task2, _ = _prepare_landing(
        w, target, cols, rules=rules, task_code="land_fanout", setup=False, stats=stats2
    )
    tok_a2 = current_item.set((task2.task_run_id, "item_a"))
    try:
        assert (
            task2.replace_landing(
                iter([{"id": 1, "city": "Pune"}, {"id": 5, "city": "Thiruvananthapuram"}]),
                item_key="item_a",
            )
            == 1
        )
    finally:
        current_item.reset(tok_a2)
    rej_after = sorted(w.rows(f"SELECT EC_ITEM_KEY, city FROM {w.name(target)}__rejects"))
    assert rej_after == [("item_a", "Thiruvananthapuram"), ("item_b", "Hyderabad")]

    # Item B exceeds ROW_LIMIT=1 (2 bad rows) -> fails, Item B's landing rows stay unchanged
    tok_b2 = current_item.set((task2.task_run_id, "item_b"))
    try:
        with pytest.raises(EtlCraftError, match="load rule limit exceeded"):
            task2.replace_landing(
                iter(
                    [
                        {"id": 6, "city": "Bengaluru"},
                        {"id": 7, "city": "Hyderabad"},
                    ]
                ),
                item_key="item_b",
            )
    finally:
        current_item.reset(tok_b2)
    assert sorted(w.rows(f"SELECT id, city FROM {w.name(target)} WHERE ec_item_key='item_b'")) == [
        (3, "Goa")
    ]
    # Summed counts include item_a's 1 + item_b's 2 = 3
    assert stats2.counts() == (
        LoadRuleCount("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 3),
    )
