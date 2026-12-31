"""Every SQL action on databases reached with standard SQL only, with a failure at each step.

Set ``ETL_CRAFT_TEST_GENERIC_MYSQL`` to run them on MySQL as well, where each CREATE and DROP
commits by itself.
"""

from __future__ import annotations

import multiprocessing
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from etl_craft.config import CloningConfig
from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import (
    ConfigurationError,
    HandlerError,
    InjectedFaultError,
    SqlGuardError,
)
from etl_craft.core.load_rules import LoadRule
from etl_craft.core.text import qualify
from etl_craft.handlers import sql
from etl_craft.services.cloning import cloning_problem
from etl_craft.services.doctor import Status
from etl_craft.services.validate import validate
from etl_craft.warehouse.connection import open_warehouse
from fixtures.metadata import add_source_column, add_task
from fixtures.sql_warehouse import SqlWorld, on_generic, run_killed_sql

pytestmark = on_generic

COLUMNS = (
    ("id", "INTEGER"),
    ("name", "VARCHAR(40)"),
    ("amount", "DECIMAL(12,2)"),
    ("seen", "TIMESTAMP(6)"),
)
ROW = "SELECT 1 AS id, 'Ada' AS name, 10.50 AS amount, TIMESTAMP '2026-01-31 10:00:00' AS seen"
NEXT = "SELECT 2, 'Bob', NULL, NULL"
FIRST = f"{ROW} UNION ALL {NEXT}"
SECOND = (
    f"{ROW.replace('Ada', 'Eve')} UNION ALL {NEXT} UNION ALL SELECT 3, 'a:b \\ c%', 7, NULL"
).replace("a:b \\ c%", "Zoë 100%")
MERGE = {"MERGE_KEY": "id", "MERGE_COMPARE_COLUMNS": "name|amount|seen"}


@pytest.fixture
def world(sql_world: SqlWorld) -> SqlWorld:
    """A world where table ``t`` is declared with ``COLUMNS``."""
    declare(sql_world, "t", *COLUMNS)
    return sql_world


def declare(world: SqlWorld, table: str, *columns: tuple[str, str]) -> None:
    """Declare ``columns`` for ``table`` in columns.csv."""
    target = qualify(f"{world.schema}.{table}", world.catalog)
    with world.engine_db.begin() as conn:
        for position, (name, kind) in enumerate(columns, 1):
            add_source_column(conn, target, name, kind, position)


def create(world: SqlWorld, writer: str) -> None:
    """Create ``t`` from its contract, for ``writer``."""
    world.run("setup", SQL_ACTION="SETUP_TABLE", TARGET_OBJECT="t", SETUP_FOR=writer)


def load(world: SqlWorld, action: str, select: str, **params: str):
    """Run one load of ``t``."""
    if "MERGE" in action:
        params = {**MERGE, **params}
    return world.run("load", SQL_ACTION=action, TARGET_OBJECT="t", SELECT_QUERY=select, **params)


def read(world: SqlWorld, columns: str = "id, name", where: str = "1 = 1") -> list[tuple]:
    """Return rows of ``t`` in key order."""
    return world.rows(f"SELECT {columns} FROM {world.schema}.t WHERE {where} ORDER BY {columns}")


def assert_only_target(world: SqlWorld, *names: str) -> None:
    """No work table is left, in the warehouse or on record."""
    assert world.tables() == sorted(names)
    with world.engine_db.connect() as conn:
        events = conn.exec_driver_sql(
            "SELECT SCRATCH_OBJECT AS name, COUNT(*) AS n FROM AUD_SCRATCH_LEFTOVERS "
            "GROUP BY SCRATCH_OBJECT"
        ).all()
    assert events
    assert all(event.n >= 2 for event in events)


def test_setup_creates_the_declared_table_once(world: SqlWorld) -> None:
    """The table has the declared columns, the audit columns and a keyed ROW_ID."""
    create(world, "SCD1_MERGE")
    create(world, "SCD1_MERGE")
    columns = world.columns("t")
    assert columns[:4] == ["id", "name", "amount", "seen"]
    assert {"pipeline_run_id", "task_run_id", "create_date", "updated_by"} <= set(columns)
    assert columns[-1] == "row_id"


def test_overwrite_replaces_rows_and_audit(world: SqlWorld) -> None:
    """The second load's rows replace the first's, stamped with their run and the UTC time."""
    create(world, "OVERWRITE_TABLE")
    load(world, "OVERWRITE_TABLE", FIRST)
    run = world.new_run()
    result = load(world, "OVERWRITE_TABLE", SECOND)
    assert (result.source_count, result.insert_count) == (3, 3)
    assert read(world) == [(1, "Eve"), (2, "Bob"), (3, "Zoë 100%")]
    assert world.rows(f"SELECT DISTINCT PIPELINE_RUN_ID FROM {world.schema}.t") == [(run,)]
    ((written,),) = world.rows(f"SELECT DISTINCT UPDATE_DATE FROM {world.schema}.t")
    assert abs((datetime.now(UTC).replace(tzinfo=None) - written).total_seconds()) < 600
    ((ids,),) = world.rows(f"SELECT COUNT(DISTINCT ROW_ID) FROM {world.schema}.t")
    assert ids == 3
    assert_only_target(world, "t")


def test_append_keeps_other_loads_and_repeats_cleanly(world: SqlWorld) -> None:
    """A second try of one task run replaces its own rows; another run adds to them."""
    create(world, "APPEND_TABLE")
    load(world, "APPEND_TABLE", FIRST)
    load(world, "APPEND_TABLE", FIRST)
    assert len(read(world)) == 2
    world.new_run()
    load(world, "APPEND_TABLE", FIRST)
    assert len(read(world)) == 4


def test_create_table_needs_no_contract(sql_world: SqlWorld) -> None:
    """A throwaway table comes straight from its SELECT, and again when the SELECT changes."""
    for select, expected in (
        ("SELECT 1 AS id, 2.5 AS amount", 2),
        ("SELECT 5 AS x, 'five' AS label", 2),
    ):
        result = sql_world.run(
            "make", SQL_ACTION="CREATE_TABLE", TARGET_OBJECT="quick", SELECT_QUERY=select
        )
        assert result.insert_count == 1
        assert sql_world.columns("quick")[expected:] == [
            "pipeline_run_id",
            "pipeline_id",
            "task_run_id",
            "row_id",
        ]
    assert_only_target(sql_world, "quick")


def test_create_table_keeps_the_old_one_when_the_select_fails(sql_world: SqlWorld) -> None:
    """The new table is built first, so a broken SELECT never costs the old one."""
    make = {"SQL_ACTION": "CREATE_TABLE", "TARGET_OBJECT": "quick"}
    sql_world.run("make", SELECT_QUERY="SELECT 1 AS x", **make)
    with pytest.raises(HandlerError):
        sql_world.run("make", SELECT_QUERY="SELECT nope FROM nowhere", **make)
    assert sql_world.rows(f"SELECT x FROM {sql_world.schema}.quick") == [(1,)]


def test_drop_table(sql_world: SqlWorld) -> None:
    """The table its pipeline created this run is dropped."""
    sql_world.run(
        "make", SQL_ACTION="CREATE_TABLE", TARGET_OBJECT="quick", SELECT_QUERY="SELECT 1 AS x"
    )
    sql_world.finish("make")
    sql_world.run("drop", SQL_ACTION="DROP_TABLE", TARGET_OBJECT="quick")
    assert sql_world.tables() == []


def test_scd1_updates_inserts_and_restores(world: SqlWorld) -> None:
    """Only changed rows are written; a NULL equals a NULL; a deleted key comes back."""
    create(world, "SCD1_MERGE")
    first = load(world, "SCD1_MERGE", FIRST)
    assert (first.insert_count, first.update_count) == (2, 0)
    world.new_run()
    second = load(world, "SCD1_MERGE", SECOND)
    assert (second.source_count, second.insert_count, second.update_count) == (3, 1, 1)
    assert read(world) == [(1, "Eve"), (2, "Bob"), (3, "Zoë 100%")]
    again = load(world, "SCD1_MERGE", SECOND)
    assert (again.insert_count, again.update_count) == (0, 0)
    world.run(
        "gone",
        SQL_ACTION="DELETE_ROWS",
        TARGET_OBJECT="t",
        MERGE_KEY="id",
        SELECT_QUERY="SELECT 2 AS id",
    )
    assert read(world, "id, DELETE_FLAG", "ACTIVE_FLAG = 'N'") == [(2, "Y")]
    world.new_run()
    assert load(world, "SCD1_MERGE", SECOND).update_count == 1
    assert read(world, "id", "DELETE_FLAG = 'Y'") == []


def test_scd1_sees_a_value_become_null_and_back(world: SqlWorld) -> None:
    """NULL differs from every value, in both directions."""
    create(world, "SCD1_MERGE")
    load(world, "SCD1_MERGE", ROW)
    nulled = ROW.replace("10.50", "NULL")
    assert load(world, "SCD1_MERGE", nulled).update_count == 1
    assert read(world, "id, amount") == [(1, None)]
    assert load(world, "SCD1_MERGE", ROW).update_count == 1
    kept = load(world, "SCD1_MERGE", nulled, PRESERVE_TARGET="true")
    assert kept.update_count == 0
    assert str(read(world, "id, amount")[0][1]) == "10.50"


def test_scd2_keeps_history(world: SqlWorld) -> None:
    """A changed key has a closed and an active version; an unchanged one has one."""
    create(world, "SCD2_MERGE")
    load(world, "SCD2_MERGE", FIRST)
    world.new_run()
    result = load(world, "SCD2_MERGE", SECOND)
    assert (result.insert_count, result.update_count, result.rows_written) == (1, 1, 3)
    assert read(world, "id, name, ACTIVE_FLAG") == [
        (1, "Ada", "N"),
        (1, "Eve", "Y"),
        (2, "Bob", "Y"),
        (3, "Zoë 100%", "Y"),
    ]
    again = load(world, "SCD2_MERGE", SECOND)
    assert (again.insert_count, again.update_count) == (0, 0)


def test_hard_delete(world: SqlWorld) -> None:
    """Matching keys leave the table; the count is theirs."""
    create(world, "SCD1_MERGE")
    load(world, "SCD1_MERGE", FIRST)
    result = world.run(
        "gone",
        SQL_ACTION="DELETE_ROWS",
        TARGET_OBJECT="t",
        MERGE_KEY="id",
        HARD_DELETE="true",
        SELECT_QUERY="SELECT 2 AS id UNION ALL SELECT 2 UNION ALL SELECT 9",
    )
    assert (result.source_count, result.delete_count) == (3, 1)
    assert read(world) == [(1, "Ada")]


def test_view_is_created_and_replaced(sql_world: SqlWorld) -> None:
    """A changed SELECT replaces the view; a broken one leaves the old view alone."""
    view = {"SQL_ACTION": "CREATE_VIEW", "TARGET_OBJECT": "v"}
    sql_world.run("view", SELECT_QUERY="SELECT 1 AS x", **view)
    sql_world.run("view", SELECT_QUERY="SELECT 2 AS x", **view)
    assert sql_world.rows(f"SELECT x FROM {sql_world.schema}.v") == [(2,)]
    with pytest.raises(HandlerError, match="check the view's SELECT"):
        sql_world.run("view", SELECT_QUERY="SELECT nope FROM nowhere", **view)
    assert sql_world.rows(f"SELECT x FROM {sql_world.schema}.v") == [(2,)]


def test_schema_evolution_adds_a_declared_column(world: SqlWorld) -> None:
    """A new declared column is refused, then added when the task allows it."""
    create(world, "SCD1_MERGE")
    load(world, "SCD1_MERGE", ROW)
    target = qualify(f"{world.schema}.t", world.catalog)
    with world.engine_db.begin() as conn:
        add_source_column(conn, target, "city", "VARCHAR(20)", 5)
    wider = f"SELECT r.*, 'Pune' AS city FROM ({ROW}) r"
    with pytest.raises(SqlGuardError, match="city that the table does not have"):
        load(world, "SCD1_MERGE", wider)
    load(world, "SCD1_MERGE", wider, SCHEMA_EVOLUTION="true", MERGE_COMPARE_COLUMNS="name|city")
    assert read(world, "id, city") == [(1, "Pune")]


def test_duplicate_keys_are_refused_or_ordered(world: SqlWorld) -> None:
    """Without an order they fail naming the key; a tie fails; an order keeps its first row."""
    create(world, "SCD1_MERGE")
    twice = f"{ROW} UNION ALL {ROW.replace('Ada', 'Eve').replace('10.50', '20')}"
    with pytest.raises(SqlGuardError, match=r"more than once, for example id=1 \(2 rows\)"):
        load(world, "SCD1_MERGE", twice)
    with pytest.raises(SqlGuardError, match="leaves ties between different rows for 1 key"):
        load(world, "SCD1_MERGE", twice, MERGE_DEDUPE_ORDER="seen DESC")
    result = load(world, "SCD1_MERGE", twice, MERGE_DEDUPE_ORDER="amount DESC")
    assert (result.source_count, result.duplicate_count) == (2, 1)
    assert read(world) == [(1, "Eve")]


@pytest.mark.parametrize(
    ("select", "message"),
    [
        (ROW.replace("1 AS id", "NULL AS id"), "NULL_KEY"),
        (ROW.replace(", 10.50 AS amount", ""), "declares amount, which the SELECT does not"),
        (ROW + ", 1 AS extra", "returns extra, which columns.csv does not declare"),
        (ROW + ", 1 AS task_run_id", "which etl-craft writes itself"),
        (ROW.replace("10.50", "'abc'"), "stage the SELECT failed"),
    ],
)
def test_refusals_leave_the_target_alone(world: SqlWorld, select: str, message: str) -> None:
    """Each bad SELECT fails with its own message, before the target is written."""
    create(world, "SCD1_MERGE")
    load(world, "SCD1_MERGE", FIRST)
    before = read(world, "id, name, UPDATE_DATE")
    with pytest.raises(HandlerError, match=message):
        load(world, "SCD1_MERGE", select)
    assert read(world, "id, name, UPDATE_DATE") == before
    assert_only_target(world, "t")


def test_a_table_that_differs_from_its_contract_is_refused(world: SqlWorld) -> None:
    """The refusal names the column and both types."""
    create(world, "SCD1_MERGE")
    with world.engine_db.begin() as conn:
        conn.exec_driver_sql(
            "UPDATE CFG_COLUMNS SET DATA_TYPE='VARCHAR(50)' WHERE COLUMN_NAME='name'"
        )
    if "duckdb" in world.kind:
        return  # DuckDB stores every VARCHAR without its length, so the two types are one.
    with pytest.raises(SqlGuardError, match=r"column name is VARCHAR\(40\).*VARCHAR\(50\)"):
        load(world, "SCD1_MERGE", FIRST)


def failures(world: SqlWorld) -> list[str]:
    """Return what ``validate`` refuses."""
    return [
        f.message
        for f in validate(world.engine_db, world.config).findings
        if f.status == Status.FAIL
    ]


def test_validate_accepts_a_declared_target(world: SqlWorld) -> None:
    """A table made from its contract has no drift, whatever the database calls its types."""
    create(world, "SCD1_MERGE")
    load(world, "SCD1_MERGE", FIRST)
    assert failures(world) == []


def test_validate_names_what_the_warehouse_cannot_do(sql_world: SqlWorld) -> None:
    """Each task that cannot run is named before it runs, with what to do about it."""
    sql_world.task(
        "undeclared", SQL_ACTION="APPEND_TABLE", TARGET_OBJECT="nowhere", SELECT_QUERY=ROW
    )
    sql_world.task(
        "secure",
        SQL_ACTION="CREATE_VIEW",
        TARGET_OBJECT="v",
        SELECT_QUERY=ROW,
        SECURE_VIEW="true",
    )
    with sql_world.engine_db.begin() as conn:
        add_task(conn, sql_world.pipeline_id, "rules", "BUSINESS_RULES")
    found = "\n".join(failures(sql_world))
    assert "nowhere has no active columns in columns.csv" in found
    assert "HANDLER=BUSINESS_RULES is not available on a generic warehouse" in found
    assert "Generic has no secure views" in found


def test_other_operations_are_refused(sql_world: SqlWorld) -> None:
    """Whatever does not say it sends standard SQL never reaches the database."""
    refused = pytest.raises(ConfigurationError, match="not available on a generic warehouse")
    with refused, open_warehouse(sql_world.config):
        pass
    problem = cloning_problem(replace(sql_world.config, cloning=CloningConfig(enabled=True)))
    assert problem is not None
    assert "Cloning is not available on a generic warehouse" in problem


def test_a_load_rule_and_another_database_are_refused(world: SqlWorld) -> None:
    """Neither is ignored, and the target is not written."""
    create(world, "APPEND_TABLE")
    rule = LoadRule("name", LoadProblem.EMPTY_TEXT, LoadAction.SET_NULL, "5%")
    with pytest.raises(SqlGuardError, match=r"load_rules\.csv has active rules"):
        world.run(
            "load",
            load_rules=(rule,),
            SQL_ACTION="APPEND_TABLE",
            TARGET_OBJECT="t",
            SELECT_QUERY=FIRST,
        )
    with pytest.raises(SqlGuardError, match="writes only to the database its Jdbc_url names"):
        world.run(
            "far",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT=f"elsewhere.{world.schema}.x",
            SELECT_QUERY="SELECT 1 AS x",
        )
    assert read(world) == []


STEPS = [
    ("OVERWRITE_TABLE", "sql.replace.after_clear"),
    ("OVERWRITE_TABLE", "sql.standard.before_commit"),
    ("APPEND_TABLE", "sql.append.after_delete"),
    ("APPEND_TABLE", "sql.append.after_insert"),
    ("SCD1_MERGE", "sql.standard.after_update"),
    ("SCD1_MERGE", "sql.standard.before_commit"),
    ("SCD2_MERGE", "sql.standard.after_update"),
    ("SCD2_MERGE", "sql.standard.before_commit"),
]


@pytest.mark.parametrize("kill", [False, True], ids=["error", "killed"])
@pytest.mark.parametrize(("kind", "point"), STEPS)
def test_a_failure_at_each_step_undoes_the_load(
    world: SqlWorld, monkeypatch: pytest.MonkeyPatch, kind: str, point: str, kill: bool
) -> None:
    """The target keeps its rows, and the next try loads everything and cleans up."""
    create(world, kind)
    load(world, kind, FIRST)
    world.new_run()
    before = read(world, "id, name, PIPELINE_RUN_ID")
    params = {"SQL_ACTION": kind, "TARGET_OBJECT": "t", "SELECT_QUERY": SECOND}
    context = world.task("load", **params, **(MERGE if "MERGE" in kind else {}))
    if kill:
        world.warehouse.dispose()
        world.engine_db.dispose()
        child = multiprocessing.get_context("spawn").Process(
            target=run_killed_sql, args=(context, point)
        )
        child.start()
        child.join(60)
        assert child.exitcode == 137
        with world.engine_db.begin() as conn:
            conn.execute(
                text("UPDATE AUD_RESOURCE_LOCKS SET LEASE_EXPIRES_AT=:past"),
                {"past": datetime.now(UTC) - timedelta(seconds=1)},
            )
    else:
        with monkeypatch.context() as patch:
            patch.setenv("ETL_CRAFT_FAULT", point)
            with pytest.raises(InjectedFaultError):
                sql.run(context, world.engine_db)
    assert read(world, "id, name, PIPELINE_RUN_ID") == before
    world.warehouse.dispose()
    sql.run(context, world.engine_db)
    names = {name for _, name in read(world)}
    assert {"Eve", "Bob", "Zoë 100%"} <= names
    assert_only_target(world, "t")
