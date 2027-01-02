"""Load rules, business rules, reject copies and rule flags with standard SQL only."""

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import text

from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import HandlerError, InjectedFaultError, SqlGuardError
from etl_craft.core.load_rules import LoadRule, LoadRuleCount, parse_row_limit
from etl_craft.handlers import business_rules, rule_rejects, sql
from fixtures.business_rules import add_rule, run_rules
from fixtures.business_rules import rule_rejects as copies
from fixtures.metadata import add_dependency, add_table
from fixtures.sql_warehouse import SqlWorld, on_generic
from integration.warehouse.test_generic_actions import (
    FIRST,
    assert_only_target,
    create,
    declare,
    failures,
    load,
    read,
    world,
)

__all__ = ["world"]

pytestmark = on_generic

EMPTY, LONG, NULL, KEY, TWICE = (
    LoadProblem.EMPTY_TEXT,
    LoadProblem.TEXT_TOO_LONG,
    LoadProblem.NULL_VALUE,
    LoadProblem.NULL_KEY,
    LoadProblem.DUPLICATE_KEY,
)
ODD_KEY = "it's a \\ back:slash"


def rule(problem: LoadProblem, action: str, column: str | None = None, limit: str = "100%"):
    """One load rule; ``FAIL`` and ``LOAD`` take no limit."""
    bounded = None if action in {"FAIL", "LOAD"} else parse_row_limit(limit, "test")
    return LoadRule(column, problem, LoadAction(action), bounded)


def rows_of(*rows: tuple[str, str, str]) -> str:
    """A SELECT of ``id``, ``name`` and ``amount`` texts; ``seen`` is NULL."""
    return " UNION ALL ".join(
        f"SELECT {key} AS id, {name} AS name, {amount} AS amount, NULL AS seen"
        for key, name, amount in rows
    )


def rejects(world: SqlWorld, columns: str = "id, name, amount") -> list[tuple]:
    """The rejected rows, with the column and the problem each was rejected for."""
    found = world.rows(
        f"SELECT {columns}, EC_REJECT_COLUMN, EC_REJECT_REASON FROM {world.name('t__rejects')}"
    )
    return sorted(((*row[:-1], row[-1].split(":")[0]) for row in found), key=repr)


@pytest.mark.parametrize("action", ["OVERWRITE_TABLE", "APPEND_TABLE", "SCD1_MERGE", "SCD2_MERGE"])
def test_each_writing_action_rejects_trims_and_blanks(world: SqlWorld, action: str) -> None:
    """Rows that fit are written as the rules leave them; the others keep their own text."""
    create(world, action)
    select = rows_of(
        ("1", f"'{'x' * 41}'", "'1.5'"),
        ("2", "'Bob'", "''"),
        ("3", "''", "'3'"),
        ("4", "'Dee'", "'4'"),
    )
    rules = (
        rule(LONG, "TRIM", "name"),
        rule(EMPTY, "SET_NULL", "amount"),
        rule(EMPTY, "REJECT", "name"),
    )
    result = load(world, action, select, load_rules=rules)
    assert (result.source_count, result.insert_count, result.reject_count) == (4, 3, 1)
    assert set(result.load_rule_counts) == {
        LoadRuleCount("name", LONG, LoadAction.TRIM, 1),
        LoadRuleCount("amount", EMPTY, LoadAction.SET_NULL, 1),
        LoadRuleCount("name", EMPTY, LoadAction.REJECT, 1),
    }
    written = [
        (key, name, None if n is None else float(n))
        for key, name, n in read(world, "id, name, amount")
    ]
    assert written == [(1, "x" * 40, 1.5), (2, "Bob", None), (4, "Dee", 4.0)]
    assert rejects(world) == [("3", "", "3", "name", "EMPTY_TEXT")]
    assert_only_target(world, "t", "t__rejects")


def test_a_retry_replaces_its_own_rejects(world: SqlWorld) -> None:
    """The corrected try clears what the first one set aside; another run's rejects stay."""
    create(world, "APPEND_TABLE")
    rules = (rule(EMPTY, "REJECT", "name"),)
    bad, good = rows_of(("1", "''", "1")), rows_of(("1", "'Ada'", "1"))
    load(world, "APPEND_TABLE", bad, load_rules=rules)
    world.new_run()
    load(world, "APPEND_TABLE", bad, load_rules=rules)
    assert len(rejects(world)) == 2
    assert load(world, "APPEND_TABLE", good, load_rules=rules).reject_count == 0
    assert len(rejects(world)) == 1
    assert read(world) == [(1, "Ada")]


def test_merge_keys_that_are_null_or_repeated_are_rejected(world: SqlWorld) -> None:
    """Every row of a repeated key is set aside, and the keys left are loaded."""
    create(world, "SCD1_MERGE")
    select = rows_of(
        ("1", "'Ada'", "1"), ("2", "'Bob'", "2"), ("2", "'Eve'", "2"), ("NULL", "'Nil'", "3")
    )
    rules = (rule(KEY, "REJECT"), rule(TWICE, "REJECT"))
    result = load(world, "SCD1_MERGE", select, load_rules=rules)
    assert (result.insert_count, result.reject_count) == (1, 3)
    assert rejects(world, "name") == [
        ("Bob", "id", "DUPLICATE_KEY"),
        ("Eve", "id", "DUPLICATE_KEY"),
        ("Nil", "id", "NULL_KEY"),
    ]


def test_a_null_in_a_required_column_is_rejected(sql_world: SqlWorld) -> None:
    """The target's own NOT NULL decides, and the row never reaches it."""
    declare(sql_world, "t", ("id", "INTEGER"), ("name", "VARCHAR(40)"))
    with sql_world.engine_db.begin() as conn:
        conn.exec_driver_sql("UPDATE CFG_COLUMNS SET NULLABLE_FLAG='N' WHERE COLUMN_NAME='name'")
    create(sql_world, "APPEND_TABLE")
    select = "SELECT 1 AS id, 'Ada' AS name UNION ALL SELECT 2, NULL"
    result = load(sql_world, "APPEND_TABLE", select, load_rules=(rule(NULL, "REJECT"),))
    assert (result.insert_count, result.reject_count) == (1, 1)
    assert rejects(sql_world, "id") == [("2", "name", "NULL_VALUE")]


@pytest.mark.parametrize("skip", [False, True], ids=["kept", "skipped"])
def test_more_rejects_than_the_limit_fail_the_task(world: SqlWorld, skip: bool) -> None:
    """The target is not written; the rejects are kept unless the task says otherwise."""
    create(world, "APPEND_TABLE")
    select = rows_of(("1", "''", "1"), ("2", "'Bob'", "2"))
    params = {"SKIP_REJECTS_OVER_LIMIT": "true"} if skip else {}
    with pytest.raises(SqlGuardError, match=r"1 of 2 row\(s\), more than ROW_LIMIT=10%") as error:
        load(
            world,
            "APPEND_TABLE",
            select,
            load_rules=(rule(EMPTY, "REJECT", "name", "10%"),),
            **params,
        )
    assert "Most common rejects: name EMPTY_TEXT" in str(error.value)
    assert read(world) == []
    if skip:
        assert "nothing was written" in str(error.value)
        assert_only_target(world, "t")
    else:
        assert f"the rows are in {world.schema}.t__rejects" in str(error.value)
        assert len(rejects(world)) == 1
        assert_only_target(world, "t", "t__rejects")


def test_a_failing_rule_names_the_value(world: SqlWorld) -> None:
    """Nothing is written or set aside, and the counts reach the audit."""
    create(world, "APPEND_TABLE")
    select = rows_of(("1", f"'{'y' * 41}'", "1"), ("2", "''", "2"))
    rules = (rule(EMPTY, "REJECT", "name"), rule(LONG, "FAIL"))
    with pytest.raises(SqlGuardError, match=r"1 of 2 row\(s\) failed load checks.*yyy") as error:
        load(world, "APPEND_TABLE", select, load_rules=rules)
    assert LoadRuleCount("name", LONG, LoadAction.FAIL, 1) in error.value.load_rule_counts
    assert_only_target(world, "t")


@pytest.mark.parametrize("rules", [(), (LoadRule("name", EMPTY, LoadAction.FAIL),)])
def test_text_longer_than_declared_is_refused(world: SqlWorld, rules: tuple) -> None:
    """Every database refuses it, with rules or without; some would keep all of it."""
    create(world, "APPEND_TABLE")
    with pytest.raises(HandlerError) as error:
        load(world, "APPEND_TABLE", rows_of(("1", f"'{'z' * 41}'", "1")), load_rules=rules)
    message = str(error.value).lower()
    assert "text_too_long" in message or "too long" in message
    assert read(world) == []


@pytest.mark.parametrize(
    "rules", [(), (LoadRule("amount", LoadProblem.BAD_NUMBER, LoadAction.FAIL),)]
)
def test_a_value_that_does_not_convert_fails_in_the_databases_words(
    world: SqlWorld, rules: tuple
) -> None:
    """Standard SQL cannot test a conversion, so the statement fails before the target."""
    create(world, "SCD1_MERGE")
    with pytest.raises(HandlerError, match=r"(?is)stage the select.*(abc|decimal)"):
        load(world, "SCD1_MERGE", rows_of(("1", "'Ada'", "'abc'")), load_rules=rules)
    assert_only_target(world, "t")


def test_rules_that_need_more_than_standard_sql_are_refused(world: SqlWorld) -> None:
    """``validate`` names each row and what to write; the task refuses the same."""
    create(world, "APPEND_TABLE")
    rules = (
        rule(LoadProblem.BAD_DATE, "REJECT", "seen"),
        rule(LoadProblem.VALUE_CHANGES, "FAIL"),
        replace(rule(LoadProblem.BAD_DATE, "FAIL"), date_format="DD/MM/YYYY", time_zone="UTC"),
    )
    with pytest.raises(SqlGuardError) as error:
        load(world, "APPEND_TABLE", FIRST, load_rules=rules)
    validated = "\n".join(failures(world))
    for found in (str(error.value), validated):
        assert "COLUMN_NAME=seen, PROBLEM=BAD_DATE, ACTION=REJECT" in found
        assert "write ACTION=FAIL" in found
        assert "PROBLEM=VALUE_CHANGES, ACTION=FAIL" in found
        assert "DATE_FORMAT=DD/MM/YYYY" in found
        assert "TIMEZONE=UTC" in found
    assert world.tables() == ["t"]


@pytest.mark.parametrize("point", ["sql.standard.after_rejects", "sql.append.after_delete"])
def test_a_failure_after_the_rejects_leaves_the_target(
    world: SqlWorld, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    """Rejects commit first; the next try replaces them and loads the rest."""
    create(world, "APPEND_TABLE")
    rules = (rule(EMPTY, "REJECT", "name"),)
    select = rows_of(("1", "''", "1"), ("2", "'Bob'", "2"))
    with monkeypatch.context() as patch, pytest.raises(InjectedFaultError):
        patch.setenv("ETL_CRAFT_FAULT", point)
        load(world, "APPEND_TABLE", select, load_rules=rules)
    assert read(world) == []
    assert load(world, "APPEND_TABLE", select, load_rules=rules).insert_count == 1
    assert len(rejects(world)) == 1
    assert_only_target(world, "t", "t__rejects")


# Business rules


@pytest.fixture
def orders(sql_world: SqlWorld) -> SqlWorld:
    """Orders whose keys differ only in case or hold a quote and a backslash."""
    w = sql_world
    declare(w, "orders", ("order_id", "VARCHAR(40)"), ("amount", "INTEGER"))
    w.run("setup", SQL_ACTION="SETUP_TABLE", TARGET_OBJECT="orders", SETUP_FOR="APPEND_TABLE")
    insert = (
        f"INSERT INTO {w.name('orders')} (order_id, amount, EC_PIPELINE_ID, EC_PIPELINE_RUN_ID, "
        f"EC_ROW_ID)"
        " VALUES (:key, :amount, :pipeline, :run, :id)"
    )
    for number, (key, amount) in enumerate([("a", 5), ("A", -3), (ODD_KEY, -7)], 1):
        w.execute(
            insert,
            key=key,
            amount=amount,
            pipeline=w.pipeline_id,
            run=w.pipeline_run_id,
            id=number,
        )
    w.task("rules")
    with w.engine_db.begin() as conn:
        conn.exec_driver_sql(
            "UPDATE CFG_TASKS SET TASK_TYPE='BUSINESS_RULES' WHERE TASK_CODE='rules'"
        )
    return w


NEGATIVE = "SELECT order_id FROM $$rows_in_scope WHERE amount < 0"


@pytest.mark.parametrize("chunk", [400, 1])
def test_a_reject_rule_flags_copies_and_clears(
    orders: SqlWorld, monkeypatch: pytest.MonkeyPatch, chunk: int
) -> None:
    """Keys are told apart by case, and quotes and backslashes stay data."""
    w = orders
    monkeypatch.setattr(rule_rejects, "BIND_BATCH", chunk)
    add_rule(w, "neg: \\ 'x'", NEGATIVE)
    add_rule(
        w, "small", "SELECT order_id FROM $$rows_in_scope WHERE amount < 6", rule_type="REPORT"
    )
    result = run_rules(w)
    assert (result.insert_count, result.reject_count) == (5, 2)
    assert copies(w, "orders", "order_id", "amount") == [
        ("BUSINESS_RULE: neg: \\ 'x'", ODD_KEY, "-7"),
        ("BUSINESS_RULE: neg: \\ 'x'", "A", "-3"),
    ]
    w.execute(f"UPDATE {w.name('orders')} SET amount = 9 WHERE order_id = 'A'")
    w.execute(f"DELETE FROM {w.name('orders')} WHERE amount = -7")
    again = run_rules(w, rerun=True)
    assert (again.insert_count, again.update_count, again.reject_count) == (1, 4, 0)
    assert copies(w, "orders") == []


def test_a_number_key_and_a_wildcard_select(orders: SqlWorld) -> None:
    """A key that is no text is compared as text, and ``SELECT *`` is asked for its columns."""
    add_rule(orders, "all", "SELECT * FROM $$rows_in_scope WHERE amount < 0", key="ec_row_id")
    result = run_rules(orders)
    assert (result.insert_count, result.reject_count) == (2, 2)
    with orders.engine_db.connect() as conn:
        keys = conn.exec_driver_sql("SELECT FLAGGED_KEY AS k FROM AUD_BUSINESS_RULE_FLAGS").all()
    assert sorted(row.k for row in keys) == ["2", "3"]


def test_a_returned_key_outside_the_scope_is_dropped_and_a_null_fails(orders: SqlWorld) -> None:
    """The counts say so, and a rule that returns no key fails naming it."""
    outside = add_rule(orders, "outside", "SELECT 'zz' AS order_id", rule_type="REPORT")
    values = run_rules(orders).variables[f"BUSINESS_RULE_{outside}"]
    assert (values["returned"], values["flagged"], values["dropped"]) == (1, 0, 1)
    add_rule(
        orders,
        "nameless",
        "SELECT CASE WHEN amount > 0 THEN order_id END AS order_id FROM $$rows_in_scope",
    )
    with pytest.raises(HandlerError, match=r"returned 2 NULL key\(s\)"):
        run_rules(orders)


@pytest.mark.parametrize(("passed", "fails"), [("Y", False), ("N", True)])
def test_a_table_rule(orders: SqlWorld, passed: str, fails: bool) -> None:
    """One aggregate row decides; more than one row is refused."""
    add_rule(
        orders,
        "total",
        f"SELECT '{passed}' AS PASSED, MAX('3') AS OBSERVED FROM $$rows_in_scope",
        key=None,
        level="TABLE",
    )
    if fails:
        with pytest.raises(HandlerError, match="returned PASSED=N OBSERVED='3'"):
            run_rules(orders)
    else:
        run_rules(orders)
    add_rule(orders, "many", "SELECT 'Y' AS PASSED FROM $$rows_in_scope", key=None, level="TABLE")
    with pytest.raises(HandlerError, match="query returned at least 2 rows"):
        run_rules(orders)


def test_validate_asks_the_database_for_a_rules_columns(orders: SqlWorld) -> None:
    """A rule the parser cannot read is probed; one that returns no key is refused."""
    add_rule(orders, "all", "SELECT * FROM $$rows_in_scope")
    assert failures(orders) == []
    add_rule(orders, "keyless", f"SELECT x.* FROM (SELECT 1 AS n FROM {orders.name('orders')}) x")
    assert any("keyless" in message and "order_id" in message for message in failures(orders))


def test_a_rule_on_another_database_is_refused(orders: SqlWorld) -> None:
    """A generic warehouse is one database."""
    w = orders
    add_rule(w, "far", NEGATIVE)
    with w.engine_db.begin() as conn:
        far = add_table(conn, f"elsewhere.{w.schema}.orders")
        conn.execute(text("UPDATE CFG_BUSINESS_RULES SET TARGET_TABLE_ID=:far"), {"far": far})
    with pytest.raises(HandlerError, match="works only in the database its Jdbc_url names"):
        business_rules.run(replace(w.task("rules"), handler="BUSINESS_RULES"), w.engine_db)


@pytest.mark.parametrize("point", ["", "sql.append.after_delete"], ids=["loads", "fails first"])
def test_rule_flags_filter_a_later_load(
    orders: SqlWorld, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    """The flagged keys are read from a work table, which is gone afterwards."""
    w = orders
    add_rule(w, "negative", NEGATIVE)
    run_rules(w)
    w.finish("rules")
    declare(w, "clean", ("order_id", "VARCHAR(40)"), ("amount", "INTEGER"))
    w.run("setup2", SQL_ACTION="SETUP_TABLE", TARGET_OBJECT="clean", SETUP_FOR="APPEND_TABLE")
    context = w.task(
        "filtered",
        SQL_ACTION="APPEND_TABLE",
        TARGET_OBJECT="clean",
        SELECT_QUERY=f"SELECT order_id, amount FROM {w.name('orders')} "
        "WHERE order_id NOT IN ($$rule_flags(rules, REJECT))",
    )
    with w.engine_db.begin() as conn:
        add_dependency(conn, w.pipeline_id, w.tasks["filtered"], w.tasks["rules"])
    if point:
        with monkeypatch.context() as patch, pytest.raises(InjectedFaultError):
            patch.setenv("ETL_CRAFT_FAULT", point)
            sql.run(context, w.engine_db)
    assert sql.run(context, w.engine_db).insert_count == 1
    assert w.rows(f"SELECT order_id FROM {w.name('clean')}") == [("a",)]
    assert_only_target(w, "clean", "orders", "orders__rejects")


def test_rule_flags_are_refused_in_a_view(orders: SqlWorld) -> None:
    """A view outlives the work table its keys would be in."""
    w = orders
    add_rule(w, "negative", NEGATIVE)
    run_rules(w)
    w.finish("rules")
    context = w.task(
        "view",
        SQL_ACTION="CREATE_VIEW",
        TARGET_OBJECT="v",
        SELECT_QUERY=f"SELECT order_id FROM {w.name('orders')} "
        "WHERE order_id NOT IN ($$rule_flags(rules, REJECT))",
    )
    with w.engine_db.begin() as conn:
        add_dependency(conn, w.pipeline_id, w.tasks["view"], w.tasks["rules"])
    with pytest.raises(SqlGuardError, match="not available in a view on a generic warehouse"):
        sql.run(context, w.engine_db)
