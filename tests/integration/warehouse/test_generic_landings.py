"""Python landings, seeds, SQL scripts and event queries with standard SQL only."""

from __future__ import annotations

import multiprocessing
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import text

from etl_craft.core.actor import SYSTEM_ACTOR, Actor, acting_as
from etl_craft.core.enums import ActorKind
from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.enums_uploads import SeedStatus
from etl_craft.core.errors import HandlerError, InjectedFaultError, SqlGuardError
from etl_craft.core.landing import LandingStats
from etl_craft.core.load_rules import LoadRule, LoadRuleCount, parse_row_limit
from etl_craft.dialects.engine import build_engine
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.handlers.python_scripts import script_task
from etl_craft.handlers.registry import task_store
from etl_craft.handlers.sql.spec import read_sql_task
from etl_craft.handlers.sql_script import run as run_script
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.seeds import apply_seeds
from etl_craft.services.seeds import cast_problems, discover
from etl_craft.warehouse import standard_insert
from fixtures.event_waits import check_event_queries
from fixtures.landing_load_rules import _prepare_landing
from fixtures.requests import recorded_request
from fixtures.sql_warehouse import SqlWorld, on_generic
from integration.warehouse.test_generic_actions import declare, failures
from integration.warehouse.test_sql_script import script

pytestmark = on_generic

COLUMNS = (
    ("id", "INTEGER"),
    ("name", "VARCHAR(10)"),
    ("amount", "DECIMAL(12,2)"),
    ("seen", "TIMESTAMP(6)"),
    ("born", "DATE"),
    ("rate", "DOUBLE PRECISION"),
)
FULL = {
    "id": 1,
    "name": "a:\\ 'Zoë'",
    "amount": Decimal("10.50"),
    "seen": datetime(2026, 1, 31, 15, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))),
    "born": date(2001, 2, 3),
    "rate": 0.5,
}


def blank(key: object, name: object, **values: object) -> dict[str, object]:
    """A row with only the columns named."""
    return dict.fromkeys(FULL) | {"id": key, "name": name} | values


def landing(world: SqlWorld, *rules: LoadRule, **params: str):
    """A script bound to the declared table ``land``; its run's counts go to ``stats``."""
    if "land" not in world.tables():
        declare(world, "land", *COLUMNS)
        world.run("setup", SQL_ACTION="SETUP_TABLE", TARGET_OBJECT="land", SETUP_FOR="APPEND_TABLE")
    stats = LandingStats()
    task, context = _prepare_landing(
        world, "land", [], rules=rules, setup=False, stats=stats, extra_params=params
    )
    return task, context, stats


def landed(world: SqlWorld, columns: str = "id, name") -> list[tuple]:
    """The rows of ``land`` in key order."""
    return world.rows(f"SELECT {columns} FROM {world.name('land')} ORDER BY {columns}")


def rule(problem: str, action: str, column: str | None = None, limit: str = "100%") -> LoadRule:
    """One load rule."""
    bounded = None if action == "FAIL" else parse_row_limit(limit, "test")
    return LoadRule(column, LoadProblem(problem), LoadAction(action), bounded)


def test_values_arrive_as_their_columns_types(world: SqlWorld) -> None:
    """Native values, text the database reads, rounding and UTC give the same row everywhere."""
    task, context, stats = landing(world)
    rows = [
        FULL,
        blank("2", "x", amount="7.25", seen="2026-01-31 10:00:00", born="2001-02-03", rate="2"),
        blank(2.5 + 0.5, "y", amount=1.5, seen=date(2026, 1, 31), born=datetime(2001, 2, 3, 9)),
        blank(Decimal("3.5"), 42),
    ]
    assert task.replace_landing(iter(rows)) == 4
    assert stats.rejected() is None
    found = landed(world, "id, name, amount, seen, born, rate")
    assert [(row[0], row[1]) for row in found] == [
        (1, "a:\\ 'Zoë'"),
        (2, "x"),
        (3, "y"),
        (4, "42"),
    ]
    seen = datetime(2026, 1, 31, 10)
    assert [row[2:] for row in found] == [
        (Decimal("10.50"), seen, date(2001, 2, 3), 0.5),
        (Decimal("7.25"), seen, date(2001, 2, 3), 2.0),
        (Decimal("1.50"), datetime(2026, 1, 31), date(2001, 2, 3), None),
        (None, None, None, None),
    ]
    ((ids, owners, oldest),) = world.rows(
        f"SELECT COUNT(DISTINCT EC_ROW_ID), COUNT(DISTINCT EC_LANDING_TASK_ID), MIN(EC_CREATED_AT) "
        f"FROM {world.name('land')}"
    )
    assert (ids, owners) == (4, 1)
    assert abs((datetime.now(UTC).replace(tzinfo=None) - oldest).total_seconds()) < 600
    assert world.rows(f"SELECT DISTINCT EC_TASK_RUN_ID FROM {world.name('land')}") == [
        (context.task_run_id,)
    ]
    assert world.tables() == ["land"]


def test_a_second_landing_replaces_the_tasks_rows(world: SqlWorld) -> None:
    """Only the latest rows stay, and no rows is a replacement too."""
    task, _, _ = landing(world)
    task.replace_landing(iter([blank(1, "a"), blank(2, "b")]))
    task.replace_landing(iter([blank(3, "c")]))
    assert landed(world) == [(3, "c")]
    assert task.replace_landing(iter(())) == 0
    assert landed(world) == []


def test_rules_reject_trim_and_blank_before_the_database(world: SqlWorld) -> None:
    """Rejects keep the script's own text, and a later clean landing clears them."""
    task, _, stats = landing(
        world,
        rule("TEXT_TOO_LONG", "TRIM", "name"),
        rule("EMPTY_TEXT", "SET_NULL", "amount"),
        rule("EMPTY_TEXT", "REJECT", "seen"),
    )
    rows = [
        blank(1, "x" * 11, amount=""),
        blank(2, "late", seen="", amount=2.5),
        blank(3, "ok"),
    ]
    assert task.replace_landing(iter(rows)) == 2
    assert landed(world) == [(1, "x" * 10), (3, "ok")]
    assert stats.rejected() == 1
    assert set(stats.counts()) == {
        LoadRuleCount("name", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, 1),
        LoadRuleCount("amount", LoadProblem.EMPTY_TEXT, LoadAction.SET_NULL, 1),
        LoadRuleCount("seen", LoadProblem.EMPTY_TEXT, LoadAction.REJECT, 1),
    }
    table = world.name("land__rejects")
    assert world.rows(f"SELECT id, name, amount, EC_REJECT_COLUMN FROM {table}") == [
        ("2", "late", "2.5", "seen")
    ]
    task.replace_landing(iter([blank(4, "fine")]))
    assert world.rows(f"SELECT id FROM {table}") == []
    assert world.tables() == ["land", "land__rejects"]


def test_a_required_column_and_the_row_limit(world: SqlWorld) -> None:
    """Too many rejects fail the landing, and the target keeps its rows."""
    task, _, _ = landing(world)
    task.replace_landing(iter([blank(1, "old")]))
    with world.engine_db.begin() as conn:
        conn.exec_driver_sql("UPDATE CFG_COLUMNS SET NULLABLE_FLAG='N' WHERE COLUMN_NAME='name'")
    task, _, _ = landing(world, rule("NULL_VALUE", "REJECT", None, "1"))
    rows = [blank(2, None), blank(3, None), blank(4, "ok")]
    with pytest.raises(SqlGuardError, match=r"2 of 3 row\(s\), more than ROW_LIMIT=1 ") as error:
        task.replace_landing(iter(rows))
    assert "Most common rejects: name NULL_VALUE: NULL in a NOT NULL column (2 rows)" in str(
        error.value
    )
    assert landed(world) == [(1, "old")]
    assert len(world.rows(f"SELECT id FROM {world.name('land__rejects')}")) == 2


def test_failing_rows_are_all_counted(world: SqlWorld) -> None:
    """The default for text that does not fit is to fail, naming the first value."""
    task, _, stats = landing(world)
    rows = [blank(n, "y" * 11) for n in range(3)] + [blank(4, "ok")]
    with pytest.raises(SqlGuardError, match=r"3 of 4 row\(s\) failed load checks.*'yyyyyyyyyyy'"):
        task.replace_landing(iter(rows))
    assert stats.counts() == (LoadRuleCount("name", LoadProblem.TEXT_TOO_LONG, LoadAction.FAIL, 3),)
    assert world.tables() == ["land"]


@pytest.mark.parametrize(
    ("values", "column", "problem"),
    [({"id": "abc"}, "id", "BAD_NUMBER"), ({"born": "31/31/2026"}, "born", "BAD_DATE")],
)
def test_a_refused_value_is_found_by_row_and_column(
    world: SqlWorld, monkeypatch: pytest.MonkeyPatch, values: dict, column: str, problem: str
) -> None:
    """The message has the row, the column, the value and the database's own words."""
    from etl_craft.warehouse import landing as publication

    monkeypatch.setattr(publication, "BATCH_VALUES", 12)
    task, _, stats = landing(world)
    rows = [blank(n, "ok") for n in range(4)] + [blank(4, "bad") | values]
    bad = values[column]
    with pytest.raises(SqlGuardError, match=rf"row 5, column {column}: value='{bad}'") as error:
        task.replace_landing(iter(rows))
    assert "the database said: " in str(error.value)
    assert [count.problem for count in stats.counts()] == [problem]
    assert landed(world) == []
    assert world.tables() == ["land"]


def test_what_a_landing_cannot_do_is_refused(world: SqlWorld) -> None:
    """A rule that needs more than standard SQL, and a missing table."""
    task, _, _ = landing(world, rule("BAD_DATE", "SET_NULL", "born"))
    with pytest.raises(SqlGuardError, match=r"PROBLEM=BAD_DATE, ACTION=SET_NULL.*ACTION=FAIL"):
        task.replace_landing(iter([FULL]))
    assert any("PROBLEM=BAD_DATE, ACTION=SET_NULL" in message for message in failures(world))
    task, _, _ = landing(world)
    world.execute(f"DROP TABLE {world.name('land')}")
    with pytest.raises(HandlerError, match=r"target does not exist.*SETUP_TABLE"):
        task.replace_landing(iter([FULL]))


def _killed_landing(context, point):
    """Land one row in a process of its own, which dies at ``point``."""
    import os

    os.environ["ETL_CRAFT_FAULT"] = point + ":kill"
    with acting_as(SYSTEM_ACTOR):
        store = task_store(context, build_engine(context.config))
        script_task(context, store, None, {}).replace_landing(iter([blank(2, ""), blank(3, "new")]))


@pytest.mark.parametrize("kill", [False, True], ids=["error", "killed"])
@pytest.mark.parametrize(
    "point", ["landing.after_rejects", "landing.before_publish", "landing.before_commit"]
)
def test_a_failure_at_each_step_undoes_the_landing(
    world: SqlWorld, monkeypatch: pytest.MonkeyPatch, point: str, kill: bool
) -> None:
    """The target keeps its rows, and the next try lands everything and cleans up."""
    rules = (rule("EMPTY_TEXT", "REJECT", "name"),)
    task, context, _ = landing(world, *rules)
    task.replace_landing(iter([blank(1, "old")]))
    if kill:
        world.warehouse.dispose()
        world.engine_db.dispose()
        child = multiprocessing.get_context("spawn").Process(
            target=_killed_landing, args=(context, point)
        )
        child.start()
        child.join(60)
        assert child.exitcode == 137
        with world.engine_db.begin() as conn:
            conn.execute(
                text("UPDATE SYS_RESOURCE_LOCKS SET LEASE_EXPIRES_AT=:past"),
                {"past": datetime.now(UTC) - timedelta(seconds=1)},
            )
    else:
        with monkeypatch.context() as patch, pytest.raises(InjectedFaultError):
            patch.setenv("ETL_CRAFT_FAULT", point)
            task.replace_landing(iter([blank(2, ""), blank(3, "new")]))
    assert landed(world) == [(1, "old")]
    world.warehouse.dispose()
    task.replace_landing(iter([blank(2, ""), blank(3, "new")]))
    assert landed(world) == [(3, "new")]
    assert len(world.rows(f"SELECT id FROM {world.name('land__rejects')}")) == 1
    assert world.tables() == ["land", "land__rejects"]


# Seeds


SEED_COLUMNS = "COLUMN_NAME|DATA_TYPE|KEY_FLAG\nid|INTEGER|Y\nname|VARCHAR(10)|N\nborn|DATE|N\n"


def seed(world: SqlWorld, data: str, columns: str = SEED_COLUMNS):
    """Write the seed ``agents`` and load it; return its outcome."""
    folder = world.project / "seeds" / world.catalog / world.schema / "agents"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "columns.csv").write_text(columns)
    (folder / "data.csv").write_text(data)
    context = OperationContext(
        world.engine_db, world.config, Actor("deployer", ActorKind.USER), project_id=1
    )
    with selected_project(1), recorded_request(world.engine_db, "deploy"):
        (outcome,) = apply_seeds(context, discover(world.config)).loads
    return outcome


def agents(world: SqlWorld, columns: str = "id, name, born") -> list[tuple]:
    """The seeded rows in key order."""
    return world.rows(f"SELECT {columns} FROM {world.name('agents')} ORDER BY id")


def test_a_seed_creates_replaces_and_changes_shape(world: SqlWorld) -> None:
    """The same table takes new rows; new columns make it a new table."""
    first = seed(world, "id|name|born\n1|a \\ 'b'|2001-02-03\n2|Bob|2001-02-04\n")
    assert first.status == SeedStatus.LOADED, first.message
    assert agents(world) == [(1, "a \\ 'b'", date(2001, 2, 3)), (2, "Bob", date(2001, 2, 4))]
    assert seed(world, "id|name\n3|Cy\n").status == SeedStatus.LOADED
    assert agents(world) == [(3, "Cy", None)]
    wider = seed(world, "id|city\n4|Pune\n", SEED_COLUMNS + "city|VARCHAR(20)|N\n")
    assert wider.status == SeedStatus.LOADED, wider.message
    assert agents(world, "id, city") == [(4, "Pune")]
    assert len(world.rows(f"SELECT DISTINCT EC_ROW_ID FROM {world.name('agents')}")) == 1
    assert world.tables() == ["agents"]


@pytest.mark.parametrize(
    ("row", "expected"),
    [
        ("x1|Ada|", ("row 3", "column id", "'x1'", "INTEGER", "the database said")),
        ("2|elevenchars|", ("row 3", "column name", "'elevenchars'", "VARCHAR(10)")),
    ],
)
def test_a_bad_seed_value_is_named_and_keeps_the_rows(
    world: SqlWorld, row: str, expected: tuple[str, ...]
) -> None:
    """``validate`` and the load name the same file, row, column and value."""
    assert seed(world, "id|name|born\n9|old|\n".replace("|\n", "|2001-02-03\n")).status == "LOADED"
    outcome = seed(world, f"id|name|born\n1|ok|2001-02-03\n{row}2001-02-03\n")
    assert outcome.status == SeedStatus.FAILED
    with acting_as(SYSTEM_ACTOR):
        ((_, problem),) = cast_problems(world.engine_db, world.config, discover(world.config))
    for part in ("data.csv", *expected):
        assert part in outcome.message
        assert part in problem
    assert agents(world, "id, name") == [(9, "old")]
    assert world.tables() == ["agents"]


def test_a_seed_load_that_fails_half_way_is_undone(
    world: SqlWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old rows stay, and the next deploy loads the new ones."""
    seed(world, "id|name\n1|old\n")
    with monkeypatch.context() as patch:
        patch.setenv("ETL_CRAFT_FAULT", "sql.replace.after_clear")
        assert seed(world, "id|name\n2|new\n").status == SeedStatus.FAILED
    assert agents(world, "id, name") == [(1, "old")]
    assert seed(world, "id|name\n2|new\n").status == SeedStatus.LOADED
    assert agents(world, "id, name") == [(2, "new")]
    assert world.tables() == ["agents"]


# Scripts and events


def test_a_script_keeps_each_statement(world: SqlWorld) -> None:
    """A statement that fails stops the file; those before it stay."""
    table = world.name("kept")
    context = script(
        world,
        f"CREATE TABLE {table} (id BIGINT, label VARCHAR(40));"
        f"INSERT INTO {table} VALUES (:pipeline_run_id, :label);"
        f"SELECT * FROM {table};"
        f"INSERT INTO {table} VALUES (1, nope);",
        INPUT_PARAMS='{"label": "50% :x"}',
    )
    with pytest.raises(HandlerError, match="statement 4 failed"):
        run_script(context, world.engine_db)
    world.warehouse.dispose()
    assert world.rows(f"SELECT id, label FROM {table}") == [(context.pipeline_run_id, "50% :x")]


def test_an_event_query_waits_for_its_row(world: SqlWorld) -> None:
    """The first matching row releases the wait, and validate accepts the task."""
    downstream = check_event_queries(world, "events", one="1", path="/tmp/a:batch'01.csv")
    with pytest.raises(SqlGuardError, match=r"'/tmp/a\\\\' has a backslash.*Python task"):
        read_sql_task(replace(downstream, event_files=("/tmp/a\\",)))
    assert not [message for message in failures(world) if "EVENT_SQL" in message]


def test_a_lost_connection_is_not_called_a_bad_value(
    world: SqlWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A refusal that one row after another does not repeat is raised as it was."""
    from sqlalchemy.exc import OperationalError

    lost = OperationalError("INSERT", {}, Exception("gone"))
    real, calls = standard_insert._insert, []

    def once(*args):
        calls.append(args)
        if len(calls) == 1:
            raise lost
        real(*args)

    monkeypatch.setattr(standard_insert, "_insert", once)
    task, _, _ = landing(world)
    with pytest.raises(OperationalError, match="gone"):
        task.replace_landing(iter([blank(1, "a")]))
    assert landed(world) == []


@pytest.fixture
def world(sql_world: SqlWorld) -> SqlWorld:
    """A fresh schema on each database."""
    return replace(sql_world)
