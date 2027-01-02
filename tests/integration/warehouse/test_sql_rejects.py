"""Load-rule rejects on local warehouses: good rows load, the rest wait in <target>__rejects."""

from datetime import date

import pytest

from etl_craft.core.errors import HandlerError
from fixtures.sql_rejects import (
    MERGE,
    MESSY,
    SHAPE,
    check_dedupe_counts,
    check_rejects,
    loaded,
    reject_all_rules,
    set_aside,
)
from fixtures.sql_warehouse import warehouses

ORDERS = {**MERGE, "SQL_ACTION": "SCD1_MERGE", "TARGET_OBJECT": "orders"}


@pytest.mark.parametrize("merge", ["SCD1_MERGE", "SCD2_MERGE"])
def test_a_messy_merge_loads_its_good_rows_and_sets_the_rest_aside(sql_world, merge):
    check_rejects(sql_world, "orders", merge)
    assert "orders__rejects" in sql_world.tables()


def test_over_the_limit_the_most_common_reasons_are_named(sql_world):
    w = sql_world
    w.setup("orders", SHAPE, "SCD1_MERGE")
    with pytest.raises(
        HandlerError,
        match=(
            r"DUPLICATE_KEY/REJECT: 2 of 6 row\(s\), more than ROW_LIMIT=20% allows \(1\)\), "
            r"so the target was not written; the rows are in .*orders__rejects\. "
            r"Most common rejects:"
        ),
    ):
        w.run("load", **ORDERS, SELECT_QUERY=MESSY, load_rules=reject_all_rules("20%"))
    assert loaded(w, "orders") == []
    assert len(set_aside(w, "orders")) == 4


@pytest.mark.parametrize("kind", ["SCD1_MERGE", "SCD2_MERGE"])
def test_with_a_dedupe_order_duplicate_keys_load_their_first_row(sql_world, kind):
    check_dedupe_counts(sql_world, "orders", kind)


def test_skip_rejects_over_limit_writes_nothing_over_the_limit(sql_world):
    w = sql_world
    w.setup("orders", SHAPE, "SCD1_MERGE")
    params = {**ORDERS, "SELECT_QUERY": MESSY, "SKIP_REJECTS_OVER_LIMIT": "true"}
    with pytest.raises(
        HandlerError, match=r"allows \(1\)\), so nothing was written\. Most common rejects:"
    ):
        w.run("load", **params, load_rules=reject_all_rules("1"))
    assert loaded(w, "orders") == []
    assert "orders__rejects" not in w.tables()
    assert w.run("load", **params, load_rules=reject_all_rules("2")).reject_count == 4
    assert len(set_aside(w, "orders")) == 4


def test_without_a_limit_a_row_that_does_not_fit_fails_the_task(sql_world):
    w = sql_world
    w.setup("orders", SHAPE, "SCD1_MERGE")
    with pytest.raises(HandlerError):
        w.run("load", **ORDERS, SELECT_QUERY=MESSY)
    assert loaded(w, "orders") == []
    assert "orders__rejects" not in w.tables()


@pytest.mark.parametrize("action", ["APPEND_TABLE", "OVERWRITE_TABLE"])
def test_appends_and_overwrites_set_aside_values_that_do_not_cast(sql_world, action):
    w = sql_world
    w.setup("orders", SHAPE, action)
    source = (
        "SELECT CAST(1 AS BIGINT) AS id, '2026-01-31' AS order_date, 'Pune' AS city "
        "UNION ALL SELECT 2, 'someday', 'Delhi' UNION ALL SELECT NULL, '2026-01-04', 'Leh'"
    )
    params = {"SQL_ACTION": action, "TARGET_OBJECT": "orders", "SELECT_QUERY": source}
    result = w.run("load", **params, load_rules=reject_all_rules("1"))
    assert (result.source_count, result.insert_count, result.reject_count) == (3, 2, 1)
    assert loaded(w, "orders") == [(1, date(2026, 1, 31), "Pune"), (None, date(2026, 1, 4), "Leh")]
    run = w.task("load").task_run_id
    assert set_aside(w, "orders") == [
        ("2", "someday", "order_date", "bad_date: expected iso 8601 date (yyyy-mm-dd)", run)
    ]


def test_a_retry_replaces_only_its_own_rejects(sql_world):
    w = sql_world
    w.setup("orders", SHAPE, "APPEND_TABLE")
    params = {"SQL_ACTION": "APPEND_TABLE", "TARGET_OBJECT": "orders"}
    rules = reject_all_rules("5")
    w.run(
        "load",
        **params,
        SELECT_QUERY="SELECT 1 AS id, 'never' AS order_date, 'Pune' AS city",
        load_rules=rules,
    )
    first = w.task("load").task_run_id
    w.new_run()
    two_bad = (
        "SELECT 2 AS id, 'soon' AS order_date, 'Goa' AS city UNION ALL SELECT 3, 'late', 'Goa'"
    )
    w.run("load", **params, SELECT_QUERY=two_bad, load_rules=rules)
    retry = w.run(
        "load",
        **params,
        SELECT_QUERY="SELECT 3 AS id, 'late' AS order_date, 'Goa' AS city",
        load_rules=rules,
    )
    second = w.task("load").task_run_id
    assert second != first and retry.reject_count == 1
    assert set_aside(w, "orders") == [
        ("1", "never", "order_date", "bad_date: expected iso 8601 date (yyyy-mm-dd)", first),
        ("3", "late", "order_date", "bad_date: expected iso 8601 date (yyyy-mm-dd)", second),
    ]
    clean = w.run(
        "load",
        **params,
        SELECT_QUERY="SELECT 4 AS id, '2026-01-04' AS order_date, 'Leh' AS city",
        load_rules=rules,
    )
    assert clean.reject_count == 0
    assert [row[4] for row in set_aside(w, "orders")] == [first]


def test_a_new_column_in_the_select_is_added_to_the_rejects_table(sql_world):
    w = sql_world
    w.setup("orders", SHAPE, "APPEND_TABLE")
    params = {"SQL_ACTION": "APPEND_TABLE", "TARGET_OBJECT": "orders"}
    rules = reject_all_rules("1")
    w.run(
        "load",
        **params,
        SELECT_QUERY="SELECT 1 AS id, 'x' AS order_date, 'Pune' AS city",
        load_rules=rules,
    )
    w.execute(f"ALTER TABLE {w.name('orders')} ADD COLUMN region VARCHAR")
    w.run(
        "load",
        **params,
        SELECT_QUERY="SELECT 2 AS id, 'y' AS order_date, 'Goa' AS city, 'west' AS region",
        load_rules=rules,
    )
    assert w.rows(f"SELECT region FROM {w.name('orders__rejects')}") == [("west",)]


@warehouses("duckdb", "postgres")
def test_a_null_in_a_not_null_column_is_set_aside(sql_world):
    w = sql_world
    w.setup("orders", SHAPE, "APPEND_TABLE")
    w.execute(f"ALTER TABLE {w.name('orders')} ALTER COLUMN city SET NOT NULL")
    source = (
        "SELECT CAST(1 AS BIGINT) AS id, '2026-01-31' AS order_date, 'Pune' AS city "
        "UNION ALL SELECT 2, '2026-02-01', NULL"
    )
    params = {"SQL_ACTION": "APPEND_TABLE", "TARGET_OBJECT": "orders"}
    assert (
        w.run("load", **params, SELECT_QUERY=source, load_rules=reject_all_rules("1")).reject_count
        == 1
    )
    assert loaded(w, "orders") == [(1, date(2026, 1, 31), "Pune")]
    run = w.task("load").task_run_id
    assert set_aside(w, "orders") == [
        ("2", "2026-02-01", "city", "null_value: null in a not null column", run)
    ]


@warehouses("postgres")
def test_postgresql_sets_aside_text_longer_than_the_declared_length(sql_world):
    w = sql_world
    w.setup(
        "orders", "SELECT CAST(1 AS BIGINT) AS id, CAST('x' AS VARCHAR(5)) AS city", "APPEND_TABLE"
    )
    source = "SELECT 1 AS id, 'Pune' AS city UNION ALL SELECT 2, 'Bengaluru'"
    result = w.run(
        "load",
        SQL_ACTION="APPEND_TABLE",
        TARGET_OBJECT="orders",
        SELECT_QUERY=source,
        load_rules=reject_all_rules("1"),
    )
    assert result.reject_count == 1
    assert w.rows(f"SELECT id, city FROM {w.name('orders')}") == [(1, "Pune")]
    assert w.rows(f"SELECT id, city, EC_REJECT_REASON FROM {w.name('orders__rejects')}") == [
        ("2", "Bengaluru", "TEXT_TOO_LONG: longer than 5 characters")
    ]
