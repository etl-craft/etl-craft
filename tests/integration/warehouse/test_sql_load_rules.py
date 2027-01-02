"""Load rules on local warehouses: shared matrix, limits, precedence, fast path, full refresh."""

from __future__ import annotations

from datetime import date

import pytest

from etl_craft.core.enums import RefreshType
from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import HandlerError
from etl_craft.core.load_rules import LoadRule, RowLimit
from fixtures.sql_load_rules import (
    MATRIX_SECTIONS,
    _check_merge_diagnosis,
    _rule,
    _setup_declared,
)
from fixtures.sql_warehouse import warehouses


@pytest.mark.parametrize(("name", "check"), MATRIX_SECTIONS, ids=[n for n, _ in MATRIX_SECTIONS])
def test_shared_value_type_rule_matrix(sql_world, name, check):
    target = f"lr_{name}"
    try:
        check(sql_world, target)
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target + '__rejects')}")


@warehouses("postgres")
def test_merge_diagnosis_separate_update_and_insert_path(sql_world, monkeypatch):
    """Force PostgreSQL onto the separate UPDATE + INSERT merge path and verify diagnosis."""
    from etl_craft.dialects.warehouse.postgres import PostgresWarehouse

    monkeypatch.setattr(PostgresWarehouse, "supports_insert_merge", lambda self, conn: False)
    _check_merge_diagnosis(sql_world, "lr_merge_sep")


def test_two_rules_one_over_limit_one_within_limit(sql_world):
    """When one rule exceeds its ROW_LIMIT and another does not, target is not written."""
    w = sql_world
    _setup_declared(
        w,
        "orders",
        [("id", "BIGINT", "Y"), ("code", "VARCHAR(4)", "Y"), ("order_date", "DATE", "Y")],
        "OVERWRITE_TABLE",
    )
    src = (
        "SELECT CAST(1 AS BIGINT) AS id, 'longcode' AS code, '2026-01-01' AS order_date "
        "UNION ALL SELECT 2, 'ok', 'bad-date-1' "
        "UNION ALL SELECT 3, 'ok', 'bad-date-2'"
    )
    rules = (
        _rule("code", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 5),
        _rule("order_date", LoadProblem.BAD_DATE, LoadAction.REJECT, 1),
    )
    with pytest.raises(
        HandlerError,
        match=r"order_date BAD_DATE/REJECT: 2 of 3 row\(s\), more than ROW_LIMIT=1 allows \(1\)",
    ):
        w.run(
            "load",
            SQL_ACTION="OVERWRITE_TABLE",
            TARGET_OBJECT="orders",
            SELECT_QUERY=src,
            load_rules=rules,
        )
    assert w.rows(f"SELECT id FROM {w.name('orders')}") == []
    assert len(w.rows(f"SELECT id FROM {w.name('orders__rejects')}")) == 3


def test_percentage_limits_and_trim_counted_against_row_limit(sql_world):
    """TRIM and SET_NULL count toward their own rule's ROW_LIMIT, including percentages."""
    w = sql_world
    _setup_declared(
        w,
        "orders",
        [("id", "BIGINT", "Y"), ("code", "VARCHAR(4)", "Y")],
        "OVERWRITE_TABLE",
    )
    src = (
        "SELECT CAST(1 AS BIGINT) AS id, 'abcdef' AS code "
        "UNION ALL SELECT 2, 'ghijkl' "
        "UNION ALL SELECT 3, 'ok'"
    )
    # 2 of 3 rows trimmed: 50% allows 1 -> fails
    with pytest.raises(HandlerError, match=r"code TEXT_TOO_LONG/TRIM: 2 of 3"):
        w.run(
            "load",
            SQL_ACTION="OVERWRITE_TABLE",
            TARGET_OBJECT="orders",
            SELECT_QUERY=src,
            load_rules=(
                LoadRule("code", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, RowLimit(50.0, True)),
            ),
        )
    # 70% allows 2 -> succeeds and returns load_rule_counts
    res = w.run(
        "load",
        SQL_ACTION="OVERWRITE_TABLE",
        TARGET_OBJECT="orders",
        SELECT_QUERY=src,
        load_rules=(
            LoadRule("code", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, RowLimit(70.0, True)),
        ),
    )
    assert res.insert_count == 3
    assert any(
        c.column_name == "code"
        and c.problem == LoadProblem.TEXT_TOO_LONG
        and c.action == LoadAction.TRIM
        and c.row_count == 2
        for c in res.load_rule_counts
    )


def test_empty_source_with_load_rules_succeeds(sql_world):
    w = sql_world
    _setup_declared(
        w,
        "orders",
        [("id", "BIGINT", "N"), ("order_date", "DATE", "Y")],
        "APPEND_TABLE",
    )
    res = w.run(
        "load",
        SQL_ACTION="APPEND_TABLE",
        TARGET_OBJECT="orders",
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '2026-01-01' AS order_date WHERE 1 = 0",
        load_rules=(LoadRule(None, LoadProblem.BAD_DATE, LoadAction.REJECT, RowLimit(10.0, True)),),
    )
    assert (res.source_count, res.insert_count, res.reject_count) == (0, 0, 0)


def test_rule_precedence_named_over_wildcard_and_fail_over_reject(sql_world):
    """Named column beats wildcard; FAIL beats REJECT; REJECT beats TRIM/SET_NULL."""
    w = sql_world
    _setup_declared(
        w,
        "orders",
        [("id", "BIGINT", "Y"), ("city", "VARCHAR(4)", "Y"), ("note", "VARCHAR(4)", "Y")],
        "OVERWRITE_TABLE",
    )
    # Wildcard TEXT_TOO_LONG=REJECT, named city TEXT_TOO_LONG=TRIM -> city trims, note rejects
    src = (
        "SELECT CAST(1 AS BIGINT) AS id, 'Bengaluru' AS city, 'ok' AS note "
        "UNION ALL SELECT 2, 'Pune', 'toolong'"
    )
    res = w.run(
        "load",
        SQL_ACTION="OVERWRITE_TABLE",
        TARGET_OBJECT="orders",
        SELECT_QUERY=src,
        load_rules=(
            _rule(None, LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 5),
            _rule("city", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, 5),
        ),
    )
    assert (res.insert_count, res.reject_count) == (1, 1)
    assert w.rows(f"SELECT id, city, note FROM {w.name('orders')}") == [(1, "Beng", "ok")]

    # Row with both REJECT (city) and FAIL (note) -> FAIL wins and target is untouched
    src_fail = "SELECT CAST(1 AS BIGINT) AS id, 'Bengaluru' AS city, 'toolong' AS note"
    with pytest.raises(HandlerError, match="TEXT_TOO_LONG"):
        w.run(
            "load",
            SQL_ACTION="OVERWRITE_TABLE",
            TARGET_OBJECT="orders",
            SELECT_QUERY=src_fail,
            load_rules=(
                _rule("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 5),
                _rule("note", LoadProblem.TEXT_TOO_LONG, LoadAction.FAIL, None),
            ),
        )


def test_set_null_emptying_not_null_column_triggers_null_value(sql_world):
    """A value that SET_NULL emptied in a NOT NULL column is caught as NULL_VALUE."""
    w = sql_world
    _setup_declared(
        w,
        "orders",
        [("id", "BIGINT", "N"), ("order_date", "DATE", "N")],
        "APPEND_TABLE",
    )
    src = (
        "SELECT CAST(1 AS BIGINT) AS id, '2026-01-01' AS order_date "
        "UNION ALL SELECT 2, 'not-a-date'"
    )
    res = w.run(
        "load",
        SQL_ACTION="APPEND_TABLE",
        TARGET_OBJECT="orders",
        SELECT_QUERY=src,
        load_rules=(
            _rule("order_date", LoadProblem.BAD_DATE, LoadAction.SET_NULL, 5),
            _rule("order_date", LoadProblem.NULL_VALUE, LoadAction.REJECT, 5),
        ),
    )
    assert (res.insert_count, res.reject_count) == (1, 1)
    assert w.rows(f"SELECT id, order_date FROM {w.name('orders')}") == [(1, date(2026, 1, 1))]
    rej = w.rows(f"SELECT id, EC_REJECT_REASON FROM {w.name('orders__rejects')}")
    assert len(rej) == 1 and "NULL_VALUE" in str(rej[0][1])


def test_full_refresh_with_load_rules(sql_world):
    w = sql_world
    _setup_declared(
        w,
        "orders",
        [("id", "BIGINT", "Y"), ("order_date", "DATE", "Y")],
        "OVERWRITE_TABLE",
    )
    w.refresh_type = RefreshType.FULL
    src = (
        "SELECT CAST(1 AS BIGINT) AS id, '2026-01-01' AS order_date UNION ALL SELECT 2, 'bad-date'"
    )
    res = w.run(
        "load",
        SQL_ACTION="OVERWRITE_TABLE",
        TARGET_OBJECT="orders",
        SELECT_QUERY=src,
        load_rules=(_rule(None, LoadProblem.BAD_DATE, LoadAction.REJECT, 5),),
    )
    assert (res.insert_count, res.reject_count) == (1, 1)


@warehouses("duckdb", "postgres")
def test_no_rules_already_typed_columns_run_no_screening_pass(sql_world, monkeypatch):
    """Without rules, already-typed columns whose warehouse enforces them run no screening SQL."""
    w = sql_world
    _setup_declared(
        w,
        "orders",
        [("id", "BIGINT", "N"), ("order_date", "DATE", "Y"), ("city", "VARCHAR", "Y")],
        "APPEND_TABLE",
    )
    executed: list[str] = []
    from etl_craft.handlers.sql.session import Session

    original_run = Session.run

    def spy_run(self, sql, *args, **kwargs):
        executed.append(sql)
        return original_run(self, sql, *args, **kwargs)

    monkeypatch.setattr(Session, "run", spy_run)
    res = w.run(
        "load",
        SQL_ACTION="APPEND_TABLE",
        TARGET_OBJECT="orders",
        SELECT_QUERY=(
            "SELECT CAST(1 AS BIGINT) AS id, DATE '2026-06-05' AS order_date, 'Pune' AS city"
        ),
    )
    assert res.insert_count == 1
    assert not any("etl_checked_" in sql or "etl_kept_" in sql for sql in executed)


@warehouses("duckdb", "postgres")
def test_uuid_and_json_bad_value_fail_reject_and_set_null(sql_world):
    """BAD_VALUE covers broken UUID and JSON values with FAIL, REJECT and SET_NULL."""
    w = sql_world
    _setup_declared(
        w,
        "docs",
        [("id", "BIGINT", "Y"), ("u", "UUID", "Y"), ("payload", "JSON", "Y")],
        "OVERWRITE_TABLE",
    )
    params = {"SQL_ACTION": "OVERWRITE_TABLE", "TARGET_OBJECT": "docs"}
    good_uuid = "11111111-1111-4111-8111-111111111111"
    src = (
        f"SELECT CAST(1 AS BIGINT) AS id, '{good_uuid}' AS u, '{{\"a\": 1}}' AS payload "
        "UNION ALL SELECT 2, 'not-a-uuid', '{\"b\": 2}' "
        f"UNION ALL SELECT 3, '{good_uuid}', '{{broken-json'"
    )
    with pytest.raises(HandlerError, match="BAD_VALUE"):
        w.run("load_fail", **params, SELECT_QUERY=src)
    res_rej = w.run(
        "load_rej",
        **params,
        SELECT_QUERY=src,
        load_rules=(_rule(None, LoadProblem.BAD_VALUE, LoadAction.REJECT, 5),),
    )
    assert (res_rej.insert_count, res_rej.reject_count) == (1, 2)
    res_null = w.run(
        "load_null",
        **params,
        SELECT_QUERY=src,
        load_rules=(_rule(None, LoadProblem.BAD_VALUE, LoadAction.SET_NULL, 5),),
    )
    assert res_null.insert_count == 3
    rows = sorted(w.rows(f"SELECT id, u IS NULL, payload IS NULL FROM {w.name('docs')}"))
    assert rows == [(1, False, False), (2, True, False), (3, False, True)]


@warehouses("duckdb", "postgres")
@pytest.mark.parametrize("action", ["OVERWRITE_TABLE", "APPEND_TABLE", "SCD1_MERGE", "SCD2_MERGE"])
def test_failing_select_runs_once_for_all_four_writing_actions(sql_world, monkeypatch, action):
    """A SELECT that fails during staging must be sent only once, never re-run by diagnosis."""
    from etl_craft.handlers.sql.session import Session

    w = sql_world
    _setup_declared(w, "orders", [("id", "BIGINT", "N"), ("city", "VARCHAR(5)", "Y")], action)
    sent: list[str] = []
    orig_create = Session.create_scratch

    def spy_create(self, name, select_sql, **kwargs):
        if "no_such_source_table_xyz" in select_sql:
            sent.append(select_sql)
        return orig_create(self, name, select_sql, **kwargs)

    monkeypatch.setattr(Session, "create_scratch", spy_create)
    params = {"SQL_ACTION": action, "TARGET_OBJECT": "orders"}
    if action in {"SCD1_MERGE", "SCD2_MERGE"}:
        params |= {"MERGE_KEY": "id", "MERGE_COMPARE_COLUMNS": "city"}
    with pytest.raises(HandlerError):
        w.run(
            "bad_sel",
            **params,
            SELECT_QUERY="SELECT id, city FROM no_such_source_table_xyz",
        )
    assert len(sent) == 1, f"expected failing SELECT once, sent {len(sent)} times"


@warehouses("duckdb", "postgres")
@pytest.mark.parametrize("action", ["OVERWRITE_TABLE", "APPEND_TABLE", "SCD1_MERGE", "SCD2_MERGE"])
@pytest.mark.parametrize("kind", ["transient", "timeout"])
def test_transient_or_timeout_write_failure_does_not_restage(sql_world, monkeypatch, action, kind):
    """A write failing with TRANSIENT or TimeoutError must not restage and raises the original."""
    from etl_craft.core.enums import FailureClass
    from etl_craft.core.failures import Failure
    from etl_craft.handlers.sql.context import ActionContext
    from etl_craft.handlers.sql.session import Session

    w = sql_world
    _setup_declared(w, "orders", [("id", "BIGINT", "N"), ("city", "VARCHAR(5)", "Y")], action)
    stage_calls = 0
    orig_build = ActionContext.build_stage
    orig_hashed = Session.create_hashed_stage
    orig_run = Session.run

    def spy_build(self, session):
        nonlocal stage_calls
        stage_calls += 1
        return orig_build(self, session)

    def spy_hashed(self, name, select_sql, compare):
        nonlocal stage_calls
        stage_calls += 1
        return orig_hashed(self, name, select_sql, compare)

    injected = HandlerError(f"simulated {kind} write failure")
    if kind == "transient":
        injected.failure_evidence = Failure(FailureClass.TRANSIENT, "OperationalError", "08006")
    else:
        injected.__cause__ = TimeoutError("statement timed out")

    def spy_run(self, sql, *args, **kwargs):
        step = kwargs.get("step", "")
        if any(
            word in step
            for word in (
                "insert the SELECT",
                "atomically overwrite",
                "append the SELECT",
                "merge changed",
                "update changed",
                "merge closed",
                "close changed",
                "close the active version",
                "insert new",
            )
        ):
            raise injected
        return orig_run(self, sql, *args, **kwargs)

    monkeypatch.setattr(ActionContext, "build_stage", spy_build)
    monkeypatch.setattr(Session, "create_hashed_stage", spy_hashed)
    monkeypatch.setattr(Session, "run", spy_run)
    params = {"SQL_ACTION": action, "TARGET_OBJECT": "orders"}
    if action in {"SCD1_MERGE", "SCD2_MERGE"}:
        params |= {"MERGE_KEY": "id", "MERGE_COMPARE_COLUMNS": "city"}
    with pytest.raises(HandlerError) as caught:
        w.run("tr_fail", **params, SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, 'Pune' AS city")
    assert caught.value is injected
    assert stage_calls == 1, f"expected 1 stage build (no restage), got {stage_calls}"


@warehouses("duckdb", "postgres")
@pytest.mark.parametrize("action", ["SCD1_MERGE", "SCD2_MERGE"])
def test_unknown_merge_key_raises_sql_guard_error_with_and_without_rules_and_in_diagnosis(
    sql_world, action
):
    """Unknown MERGE_KEY raises SqlGuardError naming task, key, returned columns and remedy."""
    from etl_craft.core.errors import SqlGuardError

    w = sql_world
    _setup_declared(
        w,
        "orders",
        [("id", "BIGINT", "N"), ("city", "VARCHAR(5)", "Y")],
        action,
    )
    base = {
        "SQL_ACTION": action,
        "TARGET_OBJECT": "orders",
        "MERGE_KEY": "missing_key",
        "MERGE_COMPARE_COLUMNS": "city",
    }
    # 1. With load rules
    with pytest.raises(SqlGuardError) as err1:
        w.run(
            "m_rules",
            **base,
            SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, 'Pune' AS city",
            load_rules=(_rule(None, LoadProblem.DUPLICATE_KEY, LoadAction.REJECT, 5),),
        )
    msg1 = str(err1.value)
    assert "P.m_rules" in msg1 and "missing_key" in msg1 and "id" in msg1 and "city" in msg1
    assert "MERGE_KEY" in msg1

    # 2. Without rules, when screening runs (text '1' into BIGINT)
    with pytest.raises(SqlGuardError) as err2:
        w.run("m_screen", **base, SELECT_QUERY="SELECT '1' AS id, 'Pune' AS city")
    msg2 = str(err2.value)
    assert "P.m_screen" in msg2 and "missing_key" in msg2 and "id" in msg2 and "city" in msg2

    # 3. Without rules, when screening would not run initially + explicit diagnose_write_failure
    with pytest.raises(SqlGuardError) as err3:
        w.run(
            "m_diag",
            **base,
            SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, 'Bengaluru' AS city",
        )
    msg3 = str(err3.value)
    assert "P.m_diag" in msg3 and "missing_key" in msg3 and "id" in msg3 and "city" in msg3

    from etl_craft.core.enums import SqlAction
    from etl_craft.dialects.warehouse.registry import for_key
    from etl_craft.handlers.sql.rejects import diagnose_write_failure
    from etl_craft.handlers.sql.session import Session
    from etl_craft.handlers.sql.spec import SqlTask

    dialect = for_key("postgres" if w.kind == "postgres" else "duckdb")
    with w.warehouse.connect() as conn:
        sess = Session(
            conn,
            dialect,
            catalog=w.catalog,
            action=action,
            target_object=f"{w.schema}.orders",
            task_run_id=1,
            params=base,
        )
        diag_task = SqlTask(
            action=SqlAction(action),
            target_object=f"{w.schema}.orders",
            select_sql="SELECT CAST(1 AS BIGINT) AS id, 'Bengaluru' AS city",
            source="SELECT_QUERY",
            merge_key=("missing_key",),
            merge_compare_columns=("city",),
            label="P.m_explicit_diag",
        )

        def _restage() -> str:
            st = sess.scratch("diag")
            return sess.create_scratch(
                st, "SELECT CAST(1 AS BIGINT) AS id, 'Bengaluru' AS city", step="restage"
            )

        with pytest.raises(SqlGuardError) as err4:
            diagnose_write_failure(sess, diag_task, HandlerError("merge failed"), restage=_restage)
        msg4 = str(err4.value)
        assert (
            "P.m_explicit_diag" in msg4
            and "missing_key" in msg4
            and "id" in msg4
            and "city" in msg4
        )


@warehouses("duckdb", "postgres")
def test_composite_duplicate_key_refuses_named_column_and_applies_empty_column_limit(sql_world):
    """Composite MERGE_KEY refuses named DUPLICATE_KEY and enforces wildcard ROW_LIMIT."""
    from etl_craft.core.errors import EtlCraftError, SqlGuardError

    w = sql_world
    _setup_declared(
        w,
        "comp",
        [("id", "BIGINT", "N"), ("k2", "BIGINT", "N"), ("city", "VARCHAR(10)", "Y")],
        "SCD1_MERGE",
    )
    base = {
        "SQL_ACTION": "SCD1_MERGE",
        "TARGET_OBJECT": "comp",
        "MERGE_KEY": "id|k2",
        "MERGE_COMPARE_COLUMNS": "city",
    }
    dup_src = (
        "SELECT CAST(1 AS BIGINT) AS id, CAST(10 AS BIGINT) AS k2, 'a' AS city "
        "UNION ALL SELECT 1, 10, 'b' "
        "UNION ALL SELECT 1, 10, 'c' "
        "UNION ALL SELECT 2, 20, 'd' "
        "UNION ALL SELECT 2, 20, 'e' "
        "UNION ALL SELECT 3, 30, 'unique'"
    )
    for named_col in ("id", "k2"):
        with pytest.raises(
            EtlCraftError, match=r"COLUMN_NAME.*empty|leave COLUMN_NAME empty|clear COLUMN_NAME"
        ):
            w.run(
                f"comp_named_{named_col}",
                **base,
                SELECT_QUERY=dup_src,
                load_rules=(_rule(named_col, LoadProblem.DUPLICATE_KEY, LoadAction.REJECT, 2),),
            )

    # Empty COLUMN_NAME with ROW_LIMIT=2 fails when 5 duplicate rows are acted on
    with pytest.raises(SqlGuardError, match=r"ROW_LIMIT=2"):
        w.run(
            "comp_over_lim",
            **base,
            SELECT_QUERY=dup_src,
            load_rules=(_rule(None, LoadProblem.DUPLICATE_KEY, LoadAction.REJECT, 2),),
        )
    assert w.rows(f"SELECT id, k2, city FROM {w.name('comp')}") == []

    # Empty COLUMN_NAME with ROW_LIMIT=5 sets 5 duplicates aside and writes the 1 unique row
    res = w.run(
        "comp_within_lim",
        **base,
        SELECT_QUERY=dup_src,
        load_rules=(_rule(None, LoadProblem.DUPLICATE_KEY, LoadAction.REJECT, 5),),
    )
    assert (res.insert_count, res.reject_count) == (1, 5)
    assert w.rows(f"SELECT id, k2, city FROM {w.name('comp')}") == [(3, 30, "unique")]

    # Single-column MERGE_KEY may still be named
    _setup_declared(
        w,
        "single_k",
        [("id", "BIGINT", "N"), ("city", "VARCHAR(10)", "Y")],
        "SCD1_MERGE",
    )
    res_single = w.run(
        "single_named",
        SQL_ACTION="SCD1_MERGE",
        TARGET_OBJECT="single_k",
        MERGE_KEY="id",
        MERGE_COMPARE_COLUMNS="city",
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, 'a' AS city UNION ALL SELECT 1, 'b'",
        load_rules=(_rule("id", LoadProblem.DUPLICATE_KEY, LoadAction.REJECT, 2),),
    )
    assert (res_single.insert_count, res_single.reject_count) == (0, 2)


@warehouses("postgres")
def test_sql_empty_text_into_bytea_set_null(sql_world):
    """A SQL task casting '' into BYTEA with EMPTY_TEXT=SET_NULL stores NULL and counts 1."""
    w = sql_world
    _setup_declared(
        w,
        "bin_empty",
        [("id", "BIGINT", "N"), ("payload", "BYTEA", "Y")],
        "OVERWRITE_TABLE",
    )
    try:
        res = w.run(
            "load_bin_empty",
            SQL_ACTION="OVERWRITE_TABLE",
            TARGET_OBJECT="bin_empty",
            SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '' AS payload",
            load_rules=(_rule("payload", LoadProblem.EMPTY_TEXT, LoadAction.SET_NULL, 5),),
        )
        assert res.insert_count == 1
        assert w.rows(f"SELECT id, payload FROM {w.name('bin_empty')}") == [(1, None)]
        assert any(
            c.column_name == "payload"
            and c.problem == LoadProblem.EMPTY_TEXT
            and c.action == LoadAction.SET_NULL
            and c.row_count == 1
            for c in res.load_rule_counts
        ), res.load_rule_counts
    finally:
        w.execute(f"DROP TABLE IF EXISTS {w.name('bin_empty')}")
        w.execute(f"DROP TABLE IF EXISTS {w.name('bin_empty__rejects')}")
