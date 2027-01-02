"""Locks, uploads and erasure on databases with nothing but standard SQL, and failures in them."""

from __future__ import annotations

from dataclasses import replace

import pytest
from sqlalchemy import text

from etl_craft.core.actor import Actor
from etl_craft.core.enums import ActionName, ActorKind, RunStatus
from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.enums_privacy import ErasureAction
from etl_craft.core.erasure import ErasureEntry
from etl_craft.core.errors import InjectedFaultError, SqlGuardError
from etl_craft.core.load_rules import LoadRule
from etl_craft.core.text import qualify
from etl_craft.core.uploads import UploadWriter
from etl_craft.handlers import sql
from etl_craft.handlers.erasure import apply_entries
from etl_craft.services.protection import problems
from etl_craft.services.validate import validate
from fixtures.actions import act
from fixtures.metadata import add_source_column
from fixtures.sql_warehouse import on_generic
from fixtures.steward_world import Stewarded
from fixtures.stewardship import check_upload_recovery, configure_upload_world

pytestmark = on_generic

MERGES = pytest.mark.parametrize("kind", ["SCD1_MERGE", "SCD2_MERGE"])
LOCKED = b"id|name|amount|due|LOCK_LEVEL\n1|ann|1|2026-01-01|ROW\n2|bee|2|2026-02-02|NONE\n"


@pytest.fixture(params=["SCD1_MERGE", "SCD2_MERGE"])
def steward(sql_world, request) -> Stewarded:
    """A target with row 1 locked, row 2 edited but open, and row 3 that nobody edited."""
    s = Stewarded(sql_world, request.param)
    s.feed(s.row(1, "a", 1), s.row(2, "b", 2), s.row(3, "c", 3))
    s.upload(LOCKED)
    return s


def everything(s: Stewarded) -> list[tuple]:
    """Return every stored row, its audit columns included."""
    return s.w.rows(f"SELECT * FROM {s.w.name('people')} ORDER BY EC_ROW_ID")


@MERGES
@pytest.mark.parametrize(
    "point", ["before_pending", "after_pending", "after_merge", "after_committed"]
)
def test_a_process_killed_in_an_upload_is_recovered_from_the_target(
    sql_world, monkeypatch, point, kind
):
    """The next writer learns from the target whether the lost merge committed."""
    world = configure_upload_world(sql_world, kind)
    check_upload_recovery(world, monkeypatch, point, kind=kind)


@pytest.mark.parametrize("point", ["sql.standard.after_update", "sql.standard.before_commit"])
def test_a_failed_merge_leaves_rows_and_states_as_they_were(steward, monkeypatch, point):
    """Values, states and audit columns change together or not at all."""
    before = everything(steward)
    rows = [steward.row(key, "feed", key * 10, "2026-05-05") for key in (1, 2, 3, 4)]
    monkeypatch.setenv("ETL_CRAFT_FAULT", point)
    with pytest.raises(InjectedFaultError):
        steward.feed(*rows)
    monkeypatch.delenv("ETL_CRAFT_FAULT")
    assert everything(steward) == before
    result = steward.feed(*rows)
    assert (result.insert_count, result.update_count, result.reject_count) == (1, 2, 1)
    assert [steward.values(key)[:2] for key in (1, 2, 3, 4)] == [
        ("ann", 1),
        ("feed", 20),
        ("feed", 30),
        ("feed", 40),
    ]
    assert problems(steward.w.engine_db, steward.w.config) == []


def test_an_outside_change_of_an_edited_row_stops_the_next_write(steward):
    """Only etl-craft may write a row that has a protection state."""
    w = steward.w
    w.execute(f"UPDATE {w.name('people')} SET name = 'outside' WHERE id = 2")
    before = everything(steward)
    with pytest.raises(SqlGuardError) as refusal:
        steward.feed(steward.row(3, "feed", 30))
    assert "people" in str(refusal.value) and "fingerprint" in str(refusal.value)
    assert everything(steward) == before


@pytest.mark.parametrize("hard", ["false", "true"])
def test_a_delete_leaves_locked_rows_and_records_the_others(steward, hard):
    """The locked row stays, and doctor knows why the edited one is gone."""
    w = steward.w
    result = w.run(
        "remove",
        SQL_ACTION="DELETE_ROWS",
        TARGET_OBJECT="people",
        MERGE_KEY="id",
        HARD_DELETE=hard,
        SELECT_QUERY=" UNION ALL ".join(f"SELECT {key} AS id" for key in (1, 2, 3)),
    )
    left = w.rows(f"SELECT id FROM {w.name('people')} WHERE EC_ACTIVE_FLAG = 'Y' ORDER BY id")
    assert left == [(1,)]
    assert result.variables["PROTECTED_ROWS"] == 1
    assert result.delete_count == (2 if steward.kind == "SCD1_MERGE" or hard == "false" else 3)
    assert problems(w.engine_db, w.config) == []
    with w.engine_db.connect() as conn:
        statuses = conn.execute(
            text(
                "SELECT STATUS AS status FROM AUD_PROTECTION_EVENTS WHERE REQUEST_ID = "
                "(SELECT REQUEST_ID FROM AUD_PROTECTION_EVENTS WHERE EVENT_TYPE = :kind) "
                "ORDER BY PROTECTION_EVENT_ID"
            ),
            {"kind": "HARD_DELETE" if hard == "true" else "SOFT_DELETE"},
        ).scalars()
        assert list(statuses) == ["PENDING", "COMMITTED"]


def test_a_locked_target_is_never_replaced_or_reshaped(steward):
    """An action that would lose the locks is refused, and names what to do."""
    w = steward.w
    before = everything(steward)
    for action, select in (
        ("OVERWRITE_TABLE", steward.row(9, "x")),
        ("CREATE_TABLE", steward.row(9, "x")),
        ("DROP_TABLE", None),
    ):
        params = {"SELECT_QUERY": select} if select else {}
        with pytest.raises(SqlGuardError) as refusal:
            w.run("replace", SQL_ACTION=action, TARGET_OBJECT="people", **params)
        assert "people" in str(refusal.value) and "protect" in str(refusal.value)
    assert everything(steward) == before


def test_uploads_need_a_kept_table_and_an_owner_for_each_row(steward):
    """CREATE_TABLE takes no uploads, and a row of an unknown file stops the merge."""
    w = steward.w
    context = w.task(
        "create", SQL_ACTION="CREATE_TABLE", TARGET_OBJECT="other", SELECT_QUERY=steward.row(1)
    )
    with pytest.raises(SqlGuardError) as refusal:
        sql.run(replace(context, uploads=(UploadWriter(10, "alice"),)), w.engine_db)
    for part in ("P.create", "other", "SETUP_TABLE", "another action"):
        assert part in str(refusal.value)
    said = [f.message for f in validate(w.engine_db, w.config).findings if "P.create" in str(f)]
    assert any("SETUP_TABLE and write it with another action" in message for message in said), said
    steward._only_uploads()
    with w.engine_db.begin() as conn:
        conn.execute(
            text(
                "UPDATE CFG_TASK_PARAMETERS SET PARAMETER_VALUE = "
                "replace(PARAMETER_VALUE, ',UPLOAD_ID,', ',UPLOAD_ID + 90 AS UPLOAD_ID,') "
                "WHERE PARAMETER_NAME = 'SELECT_QUERY'"
            )
        )
    before = everything(steward)
    message = steward.upload(b"id|name\n2|stray\n", status=RunStatus.FAILED)
    for part in ("people", "1 staged rows", "sample=", "corrected file"):
        assert part in message
    assert everything(steward) == before


def test_erasing_a_locked_person_leaves_no_finding(steward):
    """Every version goes, the event says so, and the feed can go on."""
    w = steward.w
    entry = ErasureEntry(w.identity("people"), "name", "ann", "a" * 64)
    report = apply_entries(w.engine_db, w.config, (entry,))
    assert sum(found.rows for found in report.tables) == 1
    assert w.rows(f"SELECT COUNT(*) FROM {w.name('people')} WHERE name = 'ann'") == [(0,)]
    assert problems(w.engine_db, w.config) == []
    steward.feed(steward.row(2, "feed", 2))
    assert steward.values(2)[0] == "feed"


@pytest.mark.parametrize("action", list(ErasureAction))
def test_a_registered_person_reaches_neither_the_target_nor_its_rejects(sql_world, action):
    """A resent row is left out, or loses its name, before any load rule looks at it."""
    s = Stewarded(sql_world, "SCD1_MERGE")
    s.feed(s.row(1, "private-person", 1), s.row(2, "b", 2))
    act(
        replace(s.owner, actor=Actor("eraser", ActorKind.USER)),
        ActionName.ERASE,
        table=sql_world.name("people"),
        column="name",
        value="private-person",
        reason="request",
        action=action,
    )
    rule = LoadRule(None, LoadProblem.NULL_KEY, LoadAction.REJECT)
    rows = (s.row(1, "private-person", 5), s.row(None, "private-person", 6), s.row(None, "c", 7))
    s.feed(*rows, load_rules=(rule,))
    found = sql_world.rows(f"SELECT id, name, amount FROM {sql_world.name('people')} ORDER BY id")
    rejected = sorted((row[2], row[1]) for row in s.rejects())
    if action == ErasureAction.DROP:
        assert found == [(2, "b", 2)] and rejected == [("7", "c")]
    else:
        assert found == [(1, None, 5), (2, "b", 2)]
        assert rejected == [("6", None), ("7", "c")]


def test_every_type_of_value_reads_back_as_it_was_recorded(sql_world):
    """A locked row's fingerprint holds for decimals, floats, times and flags."""
    w = sql_world
    kinds = {
        "id": "INTEGER",
        "price": "DECIMAL(12,2)",
        "ratio": "DOUBLE PRECISION",
        "seen": "TIMESTAMP(6)",
        "due": "DATE",
        "flag": "BOOLEAN",
        "note": "VARCHAR(200)",
        "UPLOAD_ID": "BIGINT",
    }
    s = Stewarded(w, "SCD1_MERGE")
    declared = ", ".join(f"{name} {kind}" for name, kind in kinds.items())
    w.execute(f"CREATE TABLE {w.name('typed_source')} ({declared})")
    w.execute(
        f"INSERT INTO {w.name('typed_source')} (id, price, ratio, seen, due, flag, note) VALUES "
        "(1, 10.50, 0.1, TIMESTAMP '2026-01-31 10:00:00.123456', DATE '2026-02-28', TRUE, 'Zoë')"
    )
    target = qualify(f"{w.schema}.typed", w.catalog)
    with w.engine_db.begin() as conn:
        for position, (name, kind) in enumerate(kinds.items(), 1):
            add_source_column(conn, target, name, kind, position)
    names = [name for name in kinds if name not in ("id", "UPLOAD_ID")]
    merge = {"SQL_ACTION": "SCD1_MERGE", "TARGET_OBJECT": "typed", "MERGE_KEY": "id"}
    source = f"SELECT {', '.join(kinds)} FROM {w.name('typed_source')}"
    w.run("setup_typed", SQL_ACTION="SETUP_TABLE", TARGET_OBJECT="typed", SETUP_FOR="SCD1_MERGE")
    load = {**merge, "MERGE_COMPARE_COLUMNS": "|".join(names), "SELECT_QUERY": source}
    w.run("typed", **load)
    landing = w.name("people_landing")
    w.task(
        "apply",
        **load
        | {
            "MERGE_DEDUPE_ORDER": "UPLOAD_ID ASC",
            "SELECT_QUERY": f"SELECT t.id, {', '.join(f't.{name}' for name in names)}, "
            f"l.UPLOAD_ID FROM {w.name('typed_source')} t JOIN {landing} l "
            f"ON l.name = 'lock' WHERE l.UPLOAD_ID IN ($$upload_ids)",
        },
    )
    s._only_uploads()
    s.upload(b"id|name\n1|lock\n")
    w.execute(f"UPDATE {w.name('typed_source')} SET price = 11, ratio = 0.2, flag = FALSE")
    result = w.run("typed", **load)
    assert (result.update_count, result.variables["PROTECTED_VALUES"]) == (0, 3)
    assert problems(w.engine_db, w.config) == []
