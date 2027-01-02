"""The rows that break a REJECT row rule are copied into <checked table>__rejects."""

from dataclasses import replace

import pytest
from sqlalchemy import text

from etl_craft.core.errors import HandlerError
from etl_craft.engine import locks
from etl_craft.engine.task_store import LocalTaskStore
from etl_craft.handlers import business_rules, rule_rejects
from etl_craft.warehouse.connection import is_single_writer
from fixtures.business_rules import add_rule, check_rule_reject_types, run_rules
from fixtures.business_rules import rule_rejects as copies

NEGATIVE = "SELECT order_id FROM $$rows_in_scope WHERE amount < 0"


@pytest.fixture
def world(sql_world):
    """Three orders written by this run, two with a negative amount, and a rules task."""
    w = sql_world
    w.run(
        "orders",
        SQL_ACTION="CREATE_TABLE",
        TARGET_OBJECT="orders",
        SELECT_QUERY="SELECT 10 AS order_id, 5 AS amount, 'Pune' AS city "
        "UNION ALL SELECT 11, -3, 'Delhi' UNION ALL SELECT 12, -7, NULL",
    )
    w.task("rules")
    return w


def test_only_reject_row_rules_copy_their_rows_once_per_broken_rule(world):
    w = world
    for rule_type in ("INCOMPLETE", "REPORT"):
        add_rule(w, rule_type.lower(), NEGATIVE, rule_type=rule_type)
    assert run_rules(w).reject_count is None
    assert "orders__rejects" not in w.tables()

    add_rule(w, "negative", NEGATIVE)
    add_rule(w, "big: :loss 'x'", "SELECT order_id FROM $$rows_in_scope WHERE amount < -5")
    add_rule(w, "never", "SELECT order_id FROM $$rows_in_scope WHERE amount > 99")
    result = run_rules(w)
    assert result.reject_count == 3
    assert copies(w, "orders", "order_id", "amount", "city") == [
        ("BUSINESS_RULE: big: :loss 'x'", "12", "-7", None),
        ("BUSINESS_RULE: negative", "11", "-3", "Delhi"),
        ("BUSINESS_RULE: negative", "12", "-7", None),
    ]
    task = w.task("rules")
    stamps = w.rows(
        "SELECT DISTINCT ec_pipeline_id, ec_pipeline_run_id, ec_task_run_id, ec_reject_column "
        f"FROM {w.name('orders__rejects')}"
    )
    assert stamps == [(task.pipeline_id, task.pipeline_run_id, task.task_run_id, None)]
    assert len(w.rows(f"SELECT order_id FROM {w.name('orders')}")) == 3


def test_a_rerun_replaces_only_its_own_rules_copies(world):
    w = world
    add_rule(w, "negative", NEGATIVE)
    add_rule(w, "in_delhi", "SELECT order_id FROM $$rows_in_scope WHERE city = 'Delhi'")
    assert run_rules(w).reject_count == 3
    w.execute(f"UPDATE {w.name('orders')} SET amount = 1 WHERE order_id = 11")
    assert run_rules(w, rerun=True).reject_count == 2
    assert copies(w, "orders", "order_id") == [
        ("BUSINESS_RULE: in_delhi", "11"),
        ("BUSINESS_RULE: negative", "12"),
    ]
    w.execute(f"UPDATE {w.name('orders')} SET amount = 1, city = 'Leh'")
    assert run_rules(w, rerun=True).reject_count == 0
    assert copies(w, "orders", "order_id") == []


def test_a_retry_counts_the_rows_of_rules_that_had_already_succeeded(world):
    w = world
    add_rule(w, "negative", NEGATIVE)
    broken = add_rule(w, "broken", "SELECT order_id FROM no_such_schema.no_such_table")
    with pytest.raises(HandlerError, match="broken"):
        run_rules(w)
    assert len(copies(w, "orders", "order_id")) == 2
    with w.engine_db.begin() as conn:
        conn.execute(
            text("UPDATE CFG_BUSINESS_RULES SET ACTIVE_FLAG='N' WHERE BUSINESS_RULE_ID=:rule"),
            {"rule": broken},
        )
    assert run_rules(w).reject_count == 2
    assert len(copies(w, "orders", "order_id")) == 2


def test_columns_that_need_quoting_or_hold_nested_and_binary_values_are_copied(sql_world):
    check_rule_reject_types(sql_world)


def test_keys_beyond_one_statement_are_all_copied(world, monkeypatch):
    w = world
    monkeypatch.setattr(rule_rejects, "KEY_CAP", 1)
    add_rule(w, "every", "SELECT order_id FROM $$rows_in_scope")
    assert run_rules(w).reject_count == 3
    assert [key for _, key in copies(w, "orders", "order_id")] == ["10", "11", "12"]


def test_a_rule_never_succeeds_without_its_copies(world, monkeypatch):
    w = world
    add_rule(w, "negative", NEGATIVE)

    def refuse(request):
        raise HandlerError("permission denied for schema")

    with monkeypatch.context() as patch:
        patch.setattr(rule_rejects, "save_rejects", refuse)
        with pytest.raises(
            HandlerError, match=r"copy the rejected rows to .*orders__rejects failed: .*denied"
        ):
            run_rules(w)
    with w.engine_db.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM AUD_BUSINESS_RULE_FLAGS")).scalar() == 0
    assert run_rules(w).reject_count == 2


def test_the_copy_holds_the_checked_tables_lock_unless_the_warehouse_has_one_writer(
    world, monkeypatch
):
    w = world
    add_rule(w, "negative", NEGATIVE)
    held = []
    original = LocalTaskStore.hold

    def hold(self, key, name, wait_seconds):
        held.append(key)
        return original(self, key, name, wait_seconds)

    monkeypatch.setattr(LocalTaskStore, "hold", hold)
    business_rules.run(replace(w.task("rules"), handler="BUSINESS_RULES"), w.engine_db)
    target = locks.target(w.name("orders"), w.catalog).key
    assert (target in held) == (not is_single_writer(w.config))
