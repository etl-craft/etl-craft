"""S7.CF slice 2: load rules on Python script landings across all four local warehouses."""

from __future__ import annotations

import pytest

from fixtures.landing_load_rules import (
    LANDING_MATRIX_SECTIONS,
    check_landing_fan_out_and_evolution,
)
from fixtures.sql_warehouse import warehouses


@pytest.mark.parametrize(
    ("name", "check"), LANDING_MATRIX_SECTIONS, ids=[n for n, _ in LANDING_MATRIX_SECTIONS]
)
def test_landing_load_rules_shared_matrix(sql_world, name, check):
    target = f"land_lr_{name}"
    try:
        check(sql_world, target)
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")

        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}__rejects")


def test_landing_fan_out_rejects_later_run_over_limit_and_old_rejects_table(sql_world):
    target = "land_lr_fanout"
    try:
        check_landing_fan_out_and_evolution(sql_world, target)
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")

        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}__rejects")


def test_landing_threaded_fan_out_counts_sum_and_retention_erasure(sql_world):
    """A.6 + A.8: threaded fan_out sums counts cleanly and retention/erasure work on __rejects."""
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from etl_craft.core.load_rules import LoadRuleCount
    from etl_craft.dialects.warehouse.retention import rejects_statement
    from etl_craft.engine import transitions
    from etl_craft.handlers.python_scripts import script_task
    from etl_craft.handlers.registry import task_store
    from etl_craft.scripting import ScriptResult
    from fixtures.landing_load_rules import _prepare_landing
    from fixtures.sql_load_rules import _rule

    target = "land_lr_threads"
    cols = [("id", "BIGINT", "N"), ("city", "VARCHAR(5)", "Y")]
    rules = (_rule("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 5),)
    try:
        from etl_craft.core.actor import SYSTEM_ACTOR

        _, context = _prepare_landing(
            sql_world, target, cols, rules=rules, task_code="land_threads"
        )
        with sql_world.engine_db.begin() as conn:
            tr = transitions.find_or_create_task_run(conn, context.task_id, context.pipeline_run_id)
            att = transitions.queue_attempt(conn, tr.task_run_id, SYSTEM_ACTOR)
            transitions.claim_attempt(
                conn,
                att,
                SYSTEM_ACTOR,
                owner="local",
                lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
            )
            transitions.start_attempt(conn, att, SYSTEM_ACTOR, owner="local")
        context = replace(context, task_run_id=tr.task_run_id, attempt_id=att, owner="local")
        from etl_craft.core.landing import LandingStats

        stats = LandingStats()
        task = script_task(
            context, task_store(context, sql_world.engine_db), None, {}, landing_stats=stats
        )

        def load_item(key: str) -> ScriptResult:
            rows = [
                {"id": int(key), "city": "Pune"},
                {"id": int(key) + 100, "city": f"VeryLongCity_{key}"},
            ]
            return ScriptResult(task.replace_landing(iter(rows), item_key=key))

        res = task.fan_out(["1", "2", "3", "4"], load_item, max_items=4, max_parallel=4)
        assert res.row_count == 4
        assert stats.rejected() == 4
        assert stats.counts() == (
            LoadRuleCount("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 4),
        )
        rej_table = f"{sql_world.name(target)}__rejects"
        assert len(sql_world.rows(f"SELECT EC_ITEM_KEY FROM {rej_table}")) == 4

        # Retention statement finds and deletes old rejects cleanly
        future = datetime.now(UTC) + timedelta(days=1)
        with sql_world.warehouse.begin() as conn:
            found = conn.execute(
                rejects_statement(rej_table, future, [sql_world.pipeline_id], delete=False)
            ).scalar_one()
            assert int(found) == 4
            conn.execute(rejects_statement(rej_table, future, [sql_world.pipeline_id], delete=True))
        assert sql_world.rows(f"SELECT EC_ITEM_KEY FROM {rej_table}") == []
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")

        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}__rejects")


def test_landing_exact_decimal_rounding_and_bounds(sql_world):
    """Exact half-away-from-zero Decimal rounding into SMALLINT/INT/BIGINT; rejects keep input."""
    from decimal import Decimal

    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from etl_craft.core.errors import SqlGuardError
    from fixtures.landing_load_rules import _prepare_landing
    from fixtures.sql_load_rules import _rule

    target = "land_lr_exact_round"
    cols = [
        ("id", "BIGINT", "N"),
        ("s", "SMALLINT", "Y"),
        ("i", "INTEGER", "Y"),
        ("b", "BIGINT", "Y"),
    ]
    try:
        task, _ = _prepare_landing(sql_world, target, cols, task_code="land_exact")
        in_range_rows = [
            {
                "id": 1,
                "s": Decimal("1.5"),
                "i": Decimal("-1.5"),
                "b": Decimal("9007199254740993.4"),
            },
            {
                "id": 2,
                "s": Decimal("-0.5"),
                "i": Decimal("0.49999999999999999999"),
                "b": Decimal("9223372036854775806.4"),
            },
            {
                "id": 3,
                "s": Decimal("32767.4"),
                "i": Decimal("2147483647.4"),
                "b": Decimal("9223372036854775807.4"),
            },
            {
                "id": 4,
                "s": Decimal("-32768.4"),
                "i": Decimal("-2147483648.4"),
                "b": Decimal("-9223372036854775808.4"),
            },
        ]
        assert task.replace_landing(iter(in_range_rows)) == 4
        assert sorted(sql_world.rows(f"SELECT id, s, i, b FROM {sql_world.name(target)}")) == [
            (1, 2, -2, 9007199254740993),
            (2, -1, 0, 9223372036854775806),
            (3, 32767, 2147483647, 9223372036854775807),
            (4, -32768, -2147483648, -9223372036854775808),
        ]

        # Out-of-range .5 on both sides of SMALLINT/INT/BIGINT -> BAD_NUMBER, no raw DB error
        for row in (
            {"id": 10, "s": Decimal("32767.5"), "i": 0, "b": 0},
            {"id": 11, "s": Decimal("-32768.5"), "i": 0, "b": 0},
            {"id": 12, "s": 0, "i": Decimal("2147483647.5"), "b": 0},
            {"id": 13, "s": 0, "i": Decimal("-2147483648.5"), "b": 0},
            {"id": 14, "s": 0, "i": 0, "b": Decimal("9223372036854775807.5")},
            {"id": 15, "s": 0, "i": 0, "b": Decimal("-9223372036854775808.5")},
        ):
            with pytest.raises(SqlGuardError, match="BAD_NUMBER"):
                task.replace_landing(iter([row]))

        # With VALUE_CHANGES=REJECT, __rejects keeps original '1.5', not '2'
        task_rej, _ = _prepare_landing(
            sql_world,
            target,
            cols,
            rules=(_rule("b", LoadProblem.VALUE_CHANGES, LoadAction.REJECT, 5),),
            task_code="land_exact",
            setup=False,
        )
        assert task_rej.replace_landing(iter([{"id": 1, "s": 1, "i": 1, "b": Decimal("1.5")}])) == 0
        assert sql_world.rows(f"SELECT b FROM {sql_world.name(target)}__rejects") == [("1.5",)]
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")

        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}__rejects")


def test_landing_python_types_and_refusals(sql_world):
    """Review 2: binary, bool->int, dict/list->JSON land cleanly; unsupported types fail loudly."""
    import json
    from uuid import UUID

    from etl_craft.core.errors import HandlerError
    from fixtures.landing_load_rules import _prepare_landing

    bin_type = (
        "BYTEA"
        if sql_world.kind == "postgres"
        else "BLOB"
        if "duckdb" in sql_world.kind
        else "VARBINARY"
    )
    target = "land_lr_pytypes"
    cols = [
        ("id", "BIGINT", "N"),
        ("flag_num", "INTEGER", "Y"),
        ("raw_bin", bin_type, "Y"),
        ("txt", "VARCHAR(50)", "Y"),
    ]
    if sql_world.kind in {"duckdb", "postgres"}:
        cols.append(("payload", "JSON", "Y"))
    try:
        task, _ = _prepare_landing(sql_world, target, cols, task_code="land_pytypes")
        uid = UUID("12345678-1234-5678-1234-567812345678")
        r1: dict[str, object] = {
            "id": 1,
            "flag_num": True,
            "raw_bin": b"\x00\x01\xff",
            "txt": uid,
        }
        r2: dict[str, object] = {
            "id": 2,
            "flag_num": False,
            "raw_bin": bytearray(b"abc"),
            "txt": "plain",
        }
        r3: dict[str, object] = {
            "id": 3,
            "flag_num": True,
            "raw_bin": memoryview(b"\x10\x20"),
            "txt": "mv",
        }
        if sql_world.kind in {"duckdb", "postgres"}:
            r1["payload"] = {"k": 1, "ok": True}
            r2["payload"] = [1, "two"]
            r3["payload"] = '{"raw": 3}'
        assert task.replace_landing(iter([r1, r2, r3])) == 3
        got = sorted(
            sql_world.rows(f"SELECT id, flag_num, raw_bin, txt FROM {sql_world.name(target)}")
        )
        assert [(r[0], r[1], bytes(r[2]), r[3]) for r in got] == [
            (1, 1, b"\x00\x01\xff", str(uid)),
            (2, 0, b"abc", "plain"),
            (3, 1, b"\x10\x20", "mv"),
        ]
        if sql_world.kind in {"duckdb", "postgres"}:
            jrows = sorted(sql_world.rows(f"SELECT id, payload FROM {sql_world.name(target)}"))
            parsed = [
                (rid, val if isinstance(val, (dict, list)) else json.loads(str(val)))
                for rid, val in jrows
            ]
            assert parsed == [(1, {"k": 1, "ok": True}), (2, [1, "two"]), (3, {"raw": 3})]

        # Unsupported types or wrong-column types are refused with task, row, column, type, remedy
        bad_txt = dict(r1, txt=b"not-text")
        with pytest.raises(HandlerError) as err_bytes:
            task.replace_landing(iter([bad_txt]))
        assert all(p in str(err_bytes.value) for p in ("row 1", "txt", "bytes"))

        bad_obj = dict(r1, txt=object())
        with pytest.raises(HandlerError) as err_obj:
            task.replace_landing(iter([bad_obj]))
        assert all(p in str(err_obj.value) for p in ("row 1", "txt", "object"))
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")


def test_landing_error_names_task_and_item_and_script_task_hides_stats(sql_world):
    """Landing errors name PIPELINE.TASK + item; ScriptTask has no public count methods."""
    from etl_craft.core.errors import SqlGuardError
    from etl_craft.core.landing import current_item
    from etl_craft.scripting import ScriptTask
    from fixtures.landing_load_rules import _prepare_landing

    assert not hasattr(ScriptTask, "recorded_load_rule_counts")
    assert not hasattr(ScriptTask, "recorded_reject_count")

    target = "land_lr_labels"
    cols = [("id", "BIGINT", "N"), ("city", "VARCHAR(5)", "Y")]
    try:
        task, _ = _prepare_landing(sql_world, target, cols, task_code="land_labels")
        tok = current_item.set((task.task_run_id, "file_42"))
        try:
            with pytest.raises(SqlGuardError) as caught:
                task.replace_landing(iter([{"id": 1, "city": "Bengaluru"}]), item_key="file_42")
        finally:
            current_item.reset(tok)
        msg = str(caught.value)
        assert f"{task.pipeline_code}.{task.task_code}" in msg
        assert "file_42" in msg
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")


@warehouses("duckdb", "postgres")
def test_landing_unexpected_error_keeps_finished_item_counts(sql_world, monkeypatch):
    """An unexpected error inside replace_landing still keeps counts of items that finished."""
    from dataclasses import replace

    import etl_craft.warehouse.landing as landing_mod
    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from etl_craft.core.errors import HandlerError
    from etl_craft.core.load_rules import LoadRuleCount
    from etl_craft.handlers import python_scripts
    from fixtures.landing_load_rules import _prepare_landing
    from fixtures.sql_load_rules import _rule

    target = "land_lr_unexp"
    cols = [("id", "BIGINT", "N"), ("city", "VARCHAR(5)", "Y")]
    rules = (_rule("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 5),)
    script_rel = "python_scripts/land_unexp_err.py"
    script_path = sql_world.config.python_scripts_dir / "land_unexp_err.py"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        "from etl_craft.scripting import ScriptResult\n"
        "def run(task):\n"
        "    def load(item):\n"
        "        rows = [\n"
        "            {'id': 1, 'city': 'Pune'},\n"
        "            {'id': 2, 'city': 'Bengaluru'},\n"
        "        ]\n"
        "        return ScriptResult(task.replace_landing(iter(rows), item_key=item))\n"
        "    return task.fan_out(['item_1', 'item_2'], load, max_items=2, max_parallel=1)\n",
        encoding="utf-8",
    )
    real_publish = landing_mod.publish

    def flaky_publish(conn, dialect, write, rows):
        if write.item_key == "item_2":
            raise RuntimeError("unexpected boom inside replace_landing")
        return real_publish(conn, dialect, write, rows)

    monkeypatch.setattr(landing_mod, "publish", flaky_publish)
    try:
        from datetime import UTC, datetime, timedelta

        from etl_craft.core.actor import SYSTEM_ACTOR
        from etl_craft.engine import transitions

        _, context = _prepare_landing(
            sql_world,
            target,
            cols,
            rules=rules,
            task_code="land_unexp",
            extra_params={"SCRIPT_FILE": script_rel},
        )
        with sql_world.engine_db.begin() as conn:
            tr = transitions.find_or_create_task_run(conn, context.task_id, context.pipeline_run_id)
            att = transitions.queue_attempt(conn, tr.task_run_id, SYSTEM_ACTOR)
            transitions.claim_attempt(
                conn,
                att,
                SYSTEM_ACTOR,
                owner="local",
                lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
            )
            transitions.start_attempt(conn, att, SYSTEM_ACTOR, owner="local")
        context = replace(
            context,
            task_run_id=tr.task_run_id,
            attempt_id=att,
            owner="local",
            task_params={**context.task_params, "SCRIPT_FILE": script_rel},
        )
        with pytest.raises(HandlerError, match="unexpected boom inside replace_landing") as caught:
            python_scripts.run(context, sql_world.engine_db)
        assert caught.value.load_rule_counts == (
            LoadRuleCount("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 1),
        )
    finally:
        script_path.unlink(missing_ok=True)
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}__rejects")


@warehouses("duckdb", "postgres")
def test_landing_statement_budget(sql_world):
    """Statement budget for landings with and without rules, empty landing, and flag columns."""
    from datetime import date

    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from fixtures.landing_load_rules import _prepare_landing
    from fixtures.sql_load_rules import _rule

    def capture(fn):
        stmts: list[str] = []

        def on_exec(conn, cursor, statement, parameters, context, executemany):
            if conn.engine.url == sql_world.warehouse.url:
                flat = " ".join(statement.split())
                if not flat.lower().startswith(
                    (
                        "select pg_catalog.version",
                        "select current_schema",
                        "show standard_conforming_strings",
                    )
                ):
                    stmts.append(flat)

        event.listen(Engine, "before_cursor_execute", on_exec)
        try:
            fn()
        finally:
            event.remove(Engine, "before_cursor_execute", on_exec)
        return stmts

    t_text = "land_lr_budget_txt"
    t_mix = "land_lr_budget_mix"
    try:
        # 1. Text-only table without rules: 0 extra bound columns (no etl_flags), no _kept table
        task_txt, _ = _prepare_landing(
            sql_world,
            t_text,
            [("c1", "VARCHAR(10)", "Y"), ("c2", "VARCHAR(10)", "Y")],
            task_code="budget_txt",
        )
        txt_stmts = capture(lambda: task_txt.replace_landing(iter([{"c1": "a", "c2": "b"}])))
        raw_ddl_txt = [s for s in txt_stmts if "_raw" in s and s.upper().startswith("CREATE")]
        assert raw_ddl_txt and "etl_flags" not in raw_ddl_txt[0]
        assert not any("_kept" in s for s in txt_stmts)
        # No-rule 1-row landing: raw DDL + 1 insert + chk CTAS + summary SELECT + MAX(EC_ROW_ID) +
        # atomic publish (MERGE / DELETE+INSERT) + 2 scratch DROPs + PG temp/meta overhead <= 12
        assert len(txt_stmts) <= 14, f"unexpected statement count {len(txt_stmts)}: {txt_stmts}"

        # 2. Mixed table (BIGINT + DATE) without rules: at most ONE extra column (etl_flags)
        task_mix, _ = _prepare_landing(
            sql_world,
            t_mix,
            [("id", "BIGINT", "N"), ("d", "DATE", "Y"), ("city", "VARCHAR(5)", "Y")],
            task_code="budget_mix",
        )
        mix_stmts = capture(
            lambda: task_mix.replace_landing(
                iter([{"id": 1, "d": date(2026, 6, 5), "city": "Goa"}])
            )
        )
        raw_ddl_mix = [s for s in mix_stmts if "_raw" in s and s.upper().startswith("CREATE")]
        assert raw_ddl_mix and raw_ddl_mix[0].count("etl_flags") == 1
        assert not any("_kept" in s for s in mix_stmts)
        assert len(mix_stmts) <= 14, f"unexpected statement count {len(mix_stmts)}: {mix_stmts}"

        # 3. Empty landing uses the unified path (no _kept table, bounded statements)
        empty_stmts = capture(lambda: task_mix.replace_landing(iter([])))
        assert not any("_kept" in s for s in empty_stmts)
        assert len(empty_stmts) <= 13, f"unexpected empty count {len(empty_stmts)}: {empty_stmts}"

        # 4. With rules + 1 rejected row: still no _kept table; adds reject-save + count-group SQL
        task_rules, _ = _prepare_landing(
            sql_world,
            t_mix,
            [("id", "BIGINT", "N"), ("d", "DATE", "Y"), ("city", "VARCHAR(5)", "Y")],
            rules=(_rule("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 5),),
            task_code="budget_rules",
            setup=False,
        )
        rule_stmts = capture(
            lambda: task_rules.replace_landing(
                iter(
                    [
                        {"id": 1, "d": date(2026, 6, 5), "city": "Goa"},
                        {"id": 2, "d": date(2026, 6, 6), "city": "Bengaluru"},
                    ]
                )
            )
        )
        assert not any("_kept" in s for s in rule_stmts)
        assert len(rule_stmts) <= 20, f"unexpected rule count {len(rule_stmts)}: {rule_stmts}"
    finally:
        for tbl in (t_text, t_mix):
            sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(tbl)}")
            sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(tbl)}__rejects")


def test_landing_wide_table_100_columns(sql_world):
    """100 DATE/TIMESTAMP/BIGINT columns with late mixed native/text dates and fractional BIGINT."""
    from datetime import date, datetime
    from decimal import Decimal

    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from fixtures.landing_load_rules import _prepare_landing
    from fixtures.sql_load_rules import _rule

    target = "land_lr_wide100"
    cols: list[tuple[str, str, str]] = [("id", "BIGINT", "N")]
    # 99 more columns (total 100): mix DATE, TIMESTAMP, BIGINT; col 98 is DATE, col 100 is BIGINT
    for idx in range(2, 98):
        mod = idx % 3
        col_type = "DATE" if mod == 0 else ("TIMESTAMP" if mod == 1 else "BIGINT")
        cols.append((f"c{idx}", col_type, "Y"))
    cols.append(("late_dt", "DATE", "Y"))
    cols.append(("late_ts", "TIMESTAMP", "Y"))
    cols.append(("last_num", "BIGINT", "Y"))
    assert len(cols) == 100

    def make_row(row_id: int, late_dt: object, last_num: object) -> dict[str, object]:
        row: dict[str, object] = {"id": row_id}
        for name, ctype, _ in cols[1:-3]:
            if ctype == "DATE":
                row[name] = date(2026, 6, 5)
            elif ctype == "TIMESTAMP":
                row[name] = datetime(2026, 6, 5, 10, 0, 0)
            else:
                row[name] = row_id * 10
        row["late_dt"] = late_dt
        row["late_ts"] = datetime(2026, 6, 6, 12, 30, 0)
        row["last_num"] = last_num
        return row

    rules = (_rule("late_dt", LoadProblem.BAD_DATE, LoadAction.REJECT, 5, fmt="DD/MM/YYYY"),)
    try:
        task, _ = _prepare_landing(sql_world, target, cols, rules=rules, task_code="land_wide100")
        rows = [
            make_row(1, date(2026, 7, 1), Decimal("1.5")),
            make_row(2, "15/07/2026", Decimal("2.5")),
        ]
        assert task.replace_landing(iter(rows)) == 2
        got = sorted(sql_world.rows(f"SELECT id, late_dt, last_num FROM {sql_world.name(target)}"))
        assert got == [
            (1, date(2026, 7, 1), 2),
            (2, date(2026, 7, 15), 3),
        ], got
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")

        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}__rejects")


def test_landing_long_decimal_into_bigint(sql_world):
    """A >28-digit Decimal into BIGINT is BAD_NUMBER (never InvalidOperation); rejects keep text."""
    from decimal import Decimal

    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from etl_craft.core.errors import SqlGuardError
    from fixtures.landing_load_rules import _prepare_landing
    from fixtures.sql_load_rules import _rule

    target = "land_lr_longdec"
    cols = [("id", "BIGINT", "N"), ("big", "BIGINT", "Y")]
    huge = Decimal("12345678901234567890123456789.5")
    try:
        task_fail, _ = _prepare_landing(sql_world, target, cols, task_code="land_longdec")
        with pytest.raises(SqlGuardError, match="BAD_NUMBER"):
            task_fail.replace_landing(iter([{"id": 1, "big": huge}]))

        task_rej, _ = _prepare_landing(
            sql_world,
            target,
            cols,
            rules=(_rule("big", LoadProblem.BAD_NUMBER, LoadAction.REJECT, 5),),
            task_code="land_longdec",
            setup=False,
        )
        assert task_rej.replace_landing(iter([{"id": 1, "big": 7}, {"id": 2, "big": huge}])) == 1
        assert sql_world.rows(f"SELECT id, big FROM {sql_world.name(target)}") == [(1, 7)]
        rej = sql_world.rows(f"SELECT big, EC_REJECT_COLUMN FROM {sql_world.name(target)}__rejects")
        assert rej == [("12345678901234567890123456789.5", "big")]
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")

        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}__rejects")


@warehouses("duckdb", "postgres")
def test_landing_complex_interval_and_numpy_types(sql_world):
    """Arrays, DuckDB STRUCT, exact INTERVAL timedeltas, and NumPy scalars land cleanly."""
    from datetime import timedelta

    import numpy as np

    from fixtures.landing_load_rules import _prepare_landing

    target = "land_lr_complex"
    is_pg = sql_world.kind == "postgres"
    cols: list[tuple[str, str, str]] = [
        ("id", "BIGINT", "N"),
        ("nums", "INTEGER[]", "Y"),
        ("tags", "TEXT[]" if is_pg else "VARCHAR[]", "Y"),
        ("dur", "INTERVAL", "Y"),
        ("np_int", "BIGINT", "Y"),
        ("np_bool", "BOOLEAN", "Y"),
    ]
    if not is_pg:
        cols.append(("info", "STRUCT(a INTEGER, b VARCHAR)", "Y"))

    td_pos = timedelta(days=1, hours=2, microseconds=5)
    td_neg = timedelta(hours=-2)
    r1: dict[str, object] = {
        "id": 1,
        "nums": [1, 2, 3],
        "tags": ["alpha", "beta"],
        "dur": td_pos,
        "np_int": np.int64(42),
        "np_bool": np.bool_(True),
    }
    r2: dict[str, object] = {
        "id": 2,
        "nums": [],
        "tags": ["gamma"],
        "dur": td_neg,
        "np_int": np.int64(-7),
        "np_bool": np.bool_(False),
    }
    if not is_pg:
        r1["info"] = {"a": 10, "b": "hi"}
        r2["info"] = {"a": 20, "b": "bye"}
    try:
        task, _ = _prepare_landing(sql_world, target, cols, task_code="land_complex")
        assert task.replace_landing(iter([r1, r2])) == 2
        sel = "id, nums, tags, dur, np_int, np_bool" + ("" if is_pg else ", info")
        got = sorted(sql_world.rows(f"SELECT {sel} FROM {sql_world.name(target)}"))
        assert got[0][:6] == (1, [1, 2, 3], ["alpha", "beta"], td_pos, 42, True), got[0]
        assert got[1][:6] == (2, [], ["gamma"], td_neg, -7, False), got[1]
        if not is_pg:
            assert got[0][6] == {"a": 10, "b": "hi"}
            assert got[1][6] == {"a": 20, "b": "bye"}
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")


@warehouses("duckdb", "postgres")
def test_landing_json_nested_types_and_refusals(sql_world):
    """JSON columns encode date/datetime/time/UUID/exact Decimal/tuple and refuse NaN/Inf/other."""
    import json
    from datetime import date, datetime, time
    from decimal import Decimal
    from uuid import UUID

    from etl_craft.core.errors import HandlerError
    from etl_craft.core.landing import current_item
    from fixtures.landing_load_rules import _prepare_landing

    target = "land_lr_json_nested"
    json_t = "JSONB" if sql_world.kind == "postgres" else "JSON"
    cols = [("id", "BIGINT", "N"), ("payload", json_t, "Y")]
    uid = UUID("12345678-1234-5678-1234-567812345678")
    try:
        task, _ = _prepare_landing(sql_world, target, cols, task_code="land_json")
        rows = [
            {
                "id": 1,
                "payload": {
                    "d": date(2026, 6, 5),
                    "dt": datetime(2026, 6, 5, 14, 30, 0),
                    "t": time(9, 15, 30),
                    "u": uid,
                    "amt": Decimal("12.34"),
                    "seq": (1, "two", Decimal("3.5")),
                },
            }
        ]
        assert task.replace_landing(iter(rows)) == 1
        raw = sql_world.rows(f"SELECT id, payload FROM {sql_world.name(target)}")[0][1]
        parsed = json.loads(raw) if isinstance(raw, str) else raw
        assert parsed == {
            "d": "2026-06-05",
            "dt": "2026-06-05T14:30:00",
            "t": "09:15:30",
            "u": "12345678-1234-5678-1234-567812345678",
            "amt": 12.34,
            "seq": [1, "two", 3.5],
        }, parsed

        # Refuse NaN, Infinity, Decimal('NaN'), unsupported object inside JSON with full context
        tok = current_item.set((task.task_run_id, "batch_9"))
        try:
            for bad_val, expected_type in (
                ({"x": float("nan")}, "float"),
                ({"x": float("inf")}, "float"),
                ({"x": Decimal("NaN")}, "Decimal"),
                ({"x": Decimal("Infinity")}, "Decimal"),
                ({"x": object()}, "object"),
            ):
                with pytest.raises(HandlerError) as caught:
                    task.replace_landing(iter([{"id": 1, "payload": bad_val}]), item_key="batch_9")
                msg = str(caught.value)
                assert all(
                    part in msg
                    for part in (
                        f"{task.pipeline_code}.{task.task_code}",
                        "batch_9",
                        "row 1",
                        "payload",
                        expected_type,
                    )
                ), msg
        finally:
            current_item.reset(tok)
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")


@warehouses("duckdb", "postgres")
def test_landing_prepare_publication_outside_transaction(sql_world, monkeypatch):
    """prepare_landing_publication runs outside any open transaction (needed by Snowflake)."""
    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from etl_craft.warehouse.connection import warehouse_dialect
    from fixtures.landing_load_rules import _prepare_landing
    from fixtures.sql_load_rules import _rule

    target = "land_lr_prep_tx"
    cols = [("id", "BIGINT", "N"), ("city", "VARCHAR(5)", "Y")]
    dialect_cls = type(warehouse_dialect(sql_world.config))
    orig_prepare = dialect_cls.prepare_landing_publication
    in_tx: list[bool] = []

    def spy_prepare(self, conn):
        in_tx.append(bool(conn.in_transaction()))
        return orig_prepare(self, conn)

    monkeypatch.setattr(dialect_cls, "prepare_landing_publication", spy_prepare)
    try:
        # 1. Landing without rules
        task_plain, _ = _prepare_landing(sql_world, target, cols, task_code="land_prep_tx")
        assert task_plain.replace_landing(iter([{"id": 1, "city": "Goa"}])) == 1

        # 2. Landing with rules
        task_rules, _ = _prepare_landing(
            sql_world,
            target,
            cols,
            rules=(_rule("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 5),),
            task_code="land_prep_tx",
            setup=False,
        )
        assert (
            task_rules.replace_landing(
                iter([{"id": 1, "city": "Goa"}, {"id": 2, "city": "Bengaluru"}])
            )
            == 1
        )

        # 3. Empty landing
        assert task_plain.replace_landing(iter([])) == 0

        assert in_tx == [False, False, False], f"conn.in_transaction() values: {in_tx}"
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}__rejects")


@warehouses("trino_iceberg")
def test_landing_failed_screening_drops_chk_table(sql_world, monkeypatch):
    """FAIL, over-limit, and unexpected screening errors drop all etl_landing_* tables on Trino."""
    import etl_craft.warehouse.landing as wh_landing
    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from etl_craft.core.errors import EtlCraftError, SqlGuardError
    from fixtures.landing_load_rules import _prepare_landing
    from fixtures.sql_load_rules import _rule

    target = "land_lr_chk_cleanup"
    cols = [("id", "BIGINT", "N"), ("val", "BIGINT", "Y")]

    def leftover_tables() -> list[str]:
        rows = sql_world.rows(f"SHOW TABLES IN {sql_world.catalog}.{sql_world.schema}")
        return [str(r[0]) for r in rows if str(r[0]).lower().startswith("etl_landing_")]

    try:
        # 1. FAIL during screening (bad integer text with no rules)
        task_fail, _ = _prepare_landing(sql_world, target, cols, task_code="land_chk_clean")
        with pytest.raises(SqlGuardError, match="BAD_NUMBER"):
            task_fail.replace_landing(iter([{"id": 1, "val": "not-a-number"}]))
        assert leftover_tables() == [], f"leftover after FAIL: {leftover_tables()}"

        # 2. Over-limit landing
        task_over, _ = _prepare_landing(
            sql_world,
            target,
            cols,
            rules=(_rule("val", LoadProblem.BAD_NUMBER, LoadAction.REJECT, 1),),
            task_code="land_chk_clean",
            setup=False,
        )
        with pytest.raises(EtlCraftError, match="load rule limit exceeded"):
            task_over.replace_landing(iter([{"id": 1, "val": "a"}, {"id": 2, "val": "b"}]))
        assert leftover_tables() == [], f"leftover after over-limit: {leftover_tables()}"

        # 3. Unexpected error during screening
        def boom(*_args, **_kwargs):
            raise RuntimeError("boom during screening")

        monkeypatch.setattr(wh_landing, "collect_counts", boom)
        with pytest.raises(RuntimeError, match="boom during screening"):
            task_fail.replace_landing(iter([{"id": 1, "val": 10}]))
        assert leftover_tables() == [], f"leftover after unexpected error: {leftover_tables()}"

        # 4. A failing cleanup DROP must never hide the original screening error
        from sqlalchemy.engine import Connection
        from sqlalchemy.exc import OperationalError

        monkeypatch.undo()
        real_exec = Connection.execute
        chk_created = False

        def failing_drop(self, statement, *args, **kwargs):
            nonlocal chk_created
            sql_text = str(statement)
            if "CREATE TABLE" in sql_text and "_chk" in sql_text:
                chk_created = True
            if chk_created and "DROP TABLE IF EXISTS" in sql_text and "_chk" in sql_text:
                raise OperationalError("DROP", {}, Exception("drop refused"))
            return real_exec(self, statement, *args, **kwargs)

        monkeypatch.setattr(Connection, "execute", failing_drop)
        try:
            with pytest.raises(SqlGuardError, match="BAD_NUMBER"):
                task_fail.replace_landing(iter([{"id": 1, "val": "not-a-number"}]))
        finally:
            monkeypatch.undo()
        for tbl in leftover_tables():
            sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.catalog}.{sql_world.schema}.{tbl}")
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}__rejects")


def test_landing_excel_large_numbers_into_text_and_bigint(sql_world, tmp_path):
    """Full path from .xlsx with >2**53 scientific numbers into TEXT and BIGINT columns."""
    import hashlib

    import openpyxl

    from etl_craft.core.upload_reader import UploadReader
    from etl_craft.core.uploads import UploadFile
    from fixtures.landing_load_rules import _prepare_landing

    xlsx = tmp_path / "large_nums.xlsx"
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(("id", "as_text", "as_bigint"))
    sheet.append((1, 1.23456789012345e17, 1.23456789012345e17))
    sheet.append((2, 919876543210.0, 919876543210.0))
    sheet.append((3, -1.23456789012345e17, -1.23456789012345e17))
    book.save(xlsx)
    book.close()

    data = xlsx.read_bytes()
    upload = UploadFile(
        1,
        "alice",
        xlsx.name,
        len(data),
        hashlib.sha256(data).hexdigest(),
        xlsx,
        stored_name="1-large_nums.xlsx",
    )
    reader_rows = list(UploadReader(upload, "XLSX").rows())
    headers = [str(h) for h in reader_rows[0]]
    records = [dict(zip(headers, r, strict=True)) for r in reader_rows[1:]]

    target = "land_lr_xlsx_big"
    cols = [("id", "BIGINT", "N"), ("as_text", "VARCHAR(30)", "Y"), ("as_bigint", "BIGINT", "Y")]
    try:
        task, _ = _prepare_landing(sql_world, target, cols, task_code="land_xlsx_big")
        assert task.replace_landing(iter(records)) == 3
        got = sorted(sql_world.rows(f"SELECT id, as_text, as_bigint FROM {sql_world.name(target)}"))
        assert got == [
            (1, "123456789012345000", 123456789012345000),
            (2, "919876543210", 919876543210),
            (3, "-123456789012345000", -123456789012345000),
        ], got
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")


@warehouses("duckdb", "postgres")
def test_landing_retried_item_counts_once(sql_world):
    """Retried fan_out items replace their own counts; distinct items still sum."""
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    from etl_craft.core.actor import SYSTEM_ACTOR
    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from etl_craft.core.errors import HandlerError, SqlGuardError
    from etl_craft.core.landing import LandingStats, current_item
    from etl_craft.core.load_rules import LoadRuleCount
    from etl_craft.engine import transitions
    from etl_craft.handlers.python_scripts import script_task
    from etl_craft.handlers.registry import task_store
    from etl_craft.scripting import ScriptResult
    from fixtures.landing_load_rules import _prepare_landing
    from fixtures.sql_load_rules import _rule

    target = "land_lr_retry_once"
    cols = [("id", "BIGINT", "N"), ("city", "VARCHAR(5)", "Y")]
    try:
        # 1. FAIL with retries=2 counts once, not 3 times
        _, ctx_fail = _prepare_landing(sql_world, target, cols, task_code="land_retry_fail")
        with sql_world.engine_db.begin() as conn:
            tr = transitions.find_or_create_task_run(
                conn, ctx_fail.task_id, ctx_fail.pipeline_run_id
            )
            att = transitions.queue_attempt(conn, tr.task_run_id, SYSTEM_ACTOR)
            transitions.claim_attempt(
                conn,
                att,
                SYSTEM_ACTOR,
                owner="local",
                lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
            )
            transitions.start_attempt(conn, att, SYSTEM_ACTOR, owner="local")
        ctx_fail = replace(ctx_fail, task_run_id=tr.task_run_id, attempt_id=att, owner="local")
        stats_fail = LandingStats()
        task_fail = script_task(
            ctx_fail, task_store(ctx_fail, sql_world.engine_db), None, {}, landing_stats=stats_fail
        )
        with pytest.raises(HandlerError):
            task_fail.fan_out(
                ["only_item"],
                lambda k: ScriptResult(
                    task_fail.replace_landing(iter([{"id": 1, "city": "Bengaluru"}]), item_key=k)
                ),
                max_items=1,
                max_parallel=1,
                retries=2,
            )
        assert stats_fail.counts() == (
            LoadRuleCount("city", LoadProblem.TEXT_TOO_LONG, LoadAction.FAIL, 1),
        )

        # 2. Item lands with 1 reject, then fails, then lands again with 1 reject -> counts once;
        #    a second distinct item with 1 reject adds up to 2.
        rules = (_rule("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 1),)
        stats_mix = LandingStats()
        task_mix, _ = _prepare_landing(
            sql_world,
            target,
            cols,
            rules=rules,
            task_code="land_retry_mix",
            setup=False,
            stats=stats_mix,
        )
        tok_a = current_item.set((task_mix.task_run_id, "item_a"))
        try:
            assert (
                task_mix.replace_landing(
                    iter([{"id": 1, "city": "Goa"}, {"id": 2, "city": "Bengaluru"}]),
                    item_key="item_a",
                )
                == 1
            )
            with pytest.raises(SqlGuardError):
                task_mix.replace_landing(
                    iter([{"id": 1, "city": "Bengaluru"}, {"id": 2, "city": "Hyderabad"}]),
                    item_key="item_a",
                )
            assert (
                task_mix.replace_landing(
                    iter([{"id": 1, "city": "Goa"}, {"id": 2, "city": "Bengaluru"}]),
                    item_key="item_a",
                )
                == 1
            )
        finally:
            current_item.reset(tok_a)
        assert stats_mix.counts() == (
            LoadRuleCount("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 1),
        )
        assert stats_mix.rejected() == 1

        tok_b = current_item.set((task_mix.task_run_id, "item_b"))
        try:
            assert (
                task_mix.replace_landing(
                    iter([{"id": 3, "city": "Pune"}, {"id": 4, "city": "Hyderabad"}]),
                    item_key="item_b",
                )
                == 1
            )
        finally:
            current_item.reset(tok_b)
        assert stats_mix.counts() == (
            LoadRuleCount("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 2),
        )
        assert stats_mix.rejected() == 2
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}__rejects")


def test_landing_physical_not_null_honored(sql_world):
    """A column physically NOT NULL (nullable in columns.csv) still enforces NULL_VALUE."""
    from sqlalchemy import text

    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from etl_craft.core.errors import SqlGuardError
    from fixtures.landing_load_rules import _prepare_landing
    from fixtures.sql_load_rules import _rule

    target = "land_lr_phys_nn"
    cols = [("id", "BIGINT", "N"), ("req", "VARCHAR(10)", "N")]
    try:
        # Setup creates `req NOT NULL` physically; then mark `req` nullable in CFG_COLUMNS!
        task_fail, _ = _prepare_landing(sql_world, target, cols, task_code="land_phys_nn")
        with sql_world.engine_db.begin() as conn:
            conn.execute(
                text("UPDATE CFG_COLUMNS SET NULLABLE_FLAG='Y' WHERE lower(COLUMN_NAME) = 'req'")
            )
        # Re-bind task so its contract sees NULLABLE_FLAG='Y' while the warehouse has NOT NULL
        task_fail, _ = _prepare_landing(
            sql_world, target, cols, task_code="land_phys_nn", setup=False
        )
        with pytest.raises(SqlGuardError) as caught:
            task_fail.replace_landing(iter([{"id": 1, "req": None}]))
        msg = str(caught.value)
        assert "NULL_VALUE" in msg and "req" in msg, msg

        task_rej, _ = _prepare_landing(
            sql_world,
            target,
            cols,
            rules=(_rule("req", LoadProblem.NULL_VALUE, LoadAction.REJECT, 5),),
            task_code="land_phys_nn",
            setup=False,
        )
        assert task_rej.replace_landing(iter([{"id": 1, "req": "ok"}, {"id": 2, "req": None}])) == 1
        assert sql_world.rows(f"SELECT id, req FROM {sql_world.name(target)}") == [(1, "ok")]
    finally:
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}__rejects")


@warehouses("duckdb", "postgres")
def test_landing_counts_kept_when_script_returns_bad_result(sql_world):
    """A script that lands with 1 reject then returns a bare int keeps AUD_LOAD_RULE_COUNTS."""
    from dataclasses import replace
    from datetime import UTC, datetime, timedelta

    from sqlalchemy import text

    from etl_craft.core.actor import SYSTEM_ACTOR
    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from etl_craft.core.errors import HandlerError
    from etl_craft.core.load_rules import LoadRuleCount
    from etl_craft.engine import transitions
    from etl_craft.engine.repository.load_rules import AttemptScope, record_load_rule_counts
    from etl_craft.handlers import python_scripts
    from fixtures.landing_load_rules import _prepare_landing
    from fixtures.sql_load_rules import _rule

    target = "land_lr_bad_return"
    cols = [("id", "BIGINT", "N"), ("city", "VARCHAR(5)", "Y")]
    rules = (_rule("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 5),)
    script_rel = "python_scripts/land_bad_return.py"
    script_path = sql_world.config.python_scripts_dir / "land_bad_return.py"
    script_path.parent.mkdir(parents=True, exist_ok=True)
    script_path.write_text(
        "def run(task):\n"
        "    task.replace_landing(iter([\n"
        "        {'id': 1, 'city': 'Pune'},\n"
        "        {'id': 2, 'city': 'Bengaluru'},\n"
        "    ]))\n"
        "    return 1\n",
        encoding="utf-8",
    )
    try:
        _, context = _prepare_landing(
            sql_world,
            target,
            cols,
            rules=rules,
            task_code="land_bad_ret",
            extra_params={"SCRIPT_FILE": script_rel},
        )
        with sql_world.engine_db.begin() as conn:
            tr = transitions.find_or_create_task_run(conn, context.task_id, context.pipeline_run_id)
            att = transitions.queue_attempt(conn, tr.task_run_id, SYSTEM_ACTOR)
            transitions.claim_attempt(
                conn,
                att,
                SYSTEM_ACTOR,
                owner="local",
                lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
            )
            transitions.start_attempt(conn, att, SYSTEM_ACTOR, owner="local")
        context = replace(
            context,
            task_run_id=tr.task_run_id,
            attempt_id=att,
            owner="local",
            task_params={**context.task_params, "SCRIPT_FILE": script_rel},
        )
        with pytest.raises(HandlerError, match="ScriptResult") as caught:
            python_scripts.run(context, sql_world.engine_db)
        assert caught.value.load_rule_counts == (
            LoadRuleCount("city", LoadProblem.TEXT_TOO_LONG, LoadAction.REJECT, 1),
        )
        with sql_world.engine_db.begin() as conn:
            proj_id = int(
                conn.execute(
                    text("SELECT PROJECT_ID FROM CFG_PIPELINES WHERE PIPELINE_ID = :pid"),
                    {"pid": context.pipeline_id},
                ).scalar_one()
            )
            record_load_rule_counts(
                conn,
                AttemptScope(proj_id, context.pipeline_run_id, tr.task_run_id, att),
                caught.value.load_rule_counts,
            )
            rows = conn.execute(
                text(
                    "SELECT COLUMN_NAME, PROBLEM, ACTION, ROW_COUNT "
                    "FROM AUD_LOAD_RULE_COUNTS WHERE ATTEMPT_ID = :att"
                ),
                {"att": att},
            ).all()
        assert rows == [("city", "TEXT_TOO_LONG", "REJECT", 1)]
    finally:
        script_path.unlink(missing_ok=True)
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}")
        sql_world.execute(f"DROP TABLE IF EXISTS {sql_world.name(target)}__rejects")
