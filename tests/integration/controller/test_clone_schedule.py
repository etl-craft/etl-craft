"""Clones share maintenance ticks and never backlog missed intervals."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event, text

from etl_craft.config import CloningConfig
from etl_craft.controller.cloning import clone_due
from etl_craft.core.actor import Actor, ActorKind
from etl_craft.core.enums import ApiRole
from etl_craft.engine.cloning import CloneState
from etl_craft.services.operations import OperationContext
from fixtures.cloning import insert_pause
from fixtures.metadata import add_pipeline


def test_schedule_coalesces_missed_ticks_and_stops_without_running(engine_db, monkeypatch):
    from etl_craft.controller import cloning

    engine = engine_db.engine
    with engine.begin() as conn:
        add_pipeline(conn, "P")
    config = replace(engine_db.config, cloning=CloningConfig(enabled=True, every_minutes=15))
    ctx = OperationContext(engine, config, Actor("service", ActorKind.SERVICE), role=ApiRole.ADMIN)
    calls = []
    monkeypatch.setattr(cloning, "invoke", lambda selected, *_: calls.append(selected))
    now = datetime(2026, 1, 1, tzinfo=UTC)
    deadlines = {}
    stop = threading.Event()
    clone_due(ctx, now, stop, deadlines)
    clone_due(ctx, now + timedelta(minutes=1), stop, deadlines)
    assert len(calls) == 1
    clone_due(ctx, now + timedelta(minutes=90), stop, deadlines)
    assert len(calls) == 2
    assert deadlines[1] == now + timedelta(minutes=105)
    stop.set()
    clone_due(ctx, now + timedelta(minutes=120), stop, deadlines)
    assert len(calls) == 2
    assert calls[0].actor.kind == ActorKind.SYSTEM


def test_changes_for_a_copy_nobody_refreshes_are_deleted_and_it_is_copied_in_full(engine_db):
    engine, now = engine_db.engine, datetime.now(UTC)
    copies = {days: CloneState(f"{days} days old", "AUD_PIPELINE_PAUSES") for days in (6, 8, 15)}
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
    for days, copy in copies.items():
        assert copy.register(engine) is False
        copy.complete(engine, full_copy=True)
        with engine.begin() as conn:
            conn.execute(
                text("UPDATE AUD_CLONE_STATE SET COPIED_AT=:at WHERE MIRROR_ID=:mirror_id"),
                {"at": now - timedelta(days=days), "mirror_id": copy.mirror_id},
            )
    # A first copy that failed has no finished time; its registration counts instead.
    failed = CloneState("never finished", "AUD_PIPELINE_PAUSES")
    failed.register(engine)
    # Earlier versions recorded no time for one.
    unknown = CloneState("no time at all", "AUD_PIPELINE_PAUSES")
    unknown.register(engine)
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_CLONE_STATE SET COPIED_AT=NULL WHERE MIRROR_ID=:mirror_id"),
            {"mirror_id": unknown.mirror_id},
        )
        insert_pause(conn, pipeline, "changed after every copy")

    def pending(when):
        clone_due(ctx, when, threading.Event(), {})
        return {name: len(copy.pending(engine, "", 9)) for name, copy in states.items()}

    ctx = OperationContext(engine, engine_db.config, Actor("service", ActorKind.SERVICE))
    states = {**copies, "failed": failed, "unknown": unknown}
    assert pending(now) == {6: 1, 8: 1, 15: 0, "failed": 1, "unknown": 0}
    del states["unknown"]
    assert {days: copy.register(engine) for days, copy in copies.items()} == {
        6: True,
        8: False,
        15: False,
    }
    # Registering again restarted the clock of the copies that will be made in full.
    assert pending(now + timedelta(days=9)) == {6: 0, 8: 1, 15: 0, "failed": 1}
    assert pending(now + timedelta(days=15)) == {6: 0, 8: 0, 15: 0, "failed": 0}


def test_deleting_recorded_changes_keeps_no_writer_waiting(engine_db, monkeypatch):
    """The triggers write these rows again in the transactions of heartbeats and lease renewals."""
    from etl_craft.engine import cloning

    engine, later = engine_db.engine, datetime.now(UTC) + timedelta(days=15)
    ctx = OperationContext(engine, engine_db.config, Actor("service", ActorKind.SERVICE))
    copy = CloneState("abandoned", "AUD_PIPELINE_PAUSES")
    copy.register(engine)
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        for number in range(5):
            insert_pause(conn, pipeline, f"change {number}")
    monkeypatch.setattr(cloning, "FORGOTTEN_AT_ONCE", 2, raising=False)
    deleted, stop = [], threading.Event()

    def count(conn, cursor, sql, *_):
        if "DELETE FROM AUD_CLONE_CHANGES" in sql:
            deleted.append(cursor.rowcount)

    event.listen(engine, "after_cursor_execute", count)
    clone_due(ctx, later, stop, {})
    assert deleted == [2, 2, 1]
    assert copy.pending(engine, "", 9) == []

    with engine.begin() as conn:
        insert_pause(conn, pipeline, "a controller that stops leaves it for the next one")
    stop.set()
    clone_due(ctx, later, stop, {})
    assert len(copy.pending(engine, "", 9)) == 1


@pytest.mark.engine_postgres
@pytest.mark.parametrize("registers", [False, True], ids=["a writer", "the copy registers"])
def test_deleting_recorded_changes_passes_over_what_another_transaction_holds(
    postgres_database, registers
):
    """Waiting could end in a deadlock with a writer that holds one row and wants another.

    A copy that registers again reads its rows after that, so every change since then counts.
    """
    from etl_craft.engine.queries import statement
    from fixtures.engine_db import apply_schema

    engine, later = postgres_database.engine, datetime.now(UTC) + timedelta(days=15)
    apply_schema(engine)
    ctx = OperationContext(engine, postgres_database.config, Actor("service", ActorKind.SERVICE))
    copy = CloneState("abandoned", "AUD_PIPELINE_PAUSES")
    copy.register(engine)
    with engine.begin() as conn:
        held, other = (
            insert_pause(conn, add_pipeline(conn, code), "maintenance", closed=False)
            for code in ("P", "Q")
        )
    with ThreadPoolExecutor(1) as pool, engine.connect() as holder:
        if registers:
            holder.execute(
                statement(holder, "clone_register"),
                {**copy.parameters(), "signature": "", "registered_at": later, "since": later},
            )
        else:
            holder.execute(
                text(
                    "UPDATE AUD_PIPELINE_PAUSES SET RESUMED_AT=:now,RESUMED_BY='tester',"
                    "RESUMED_BY_KIND='SYSTEM' WHERE PIPELINE_PAUSE_ID=:held"
                ),
                {"held": held, "now": datetime.now(UTC)},
            )
        sweep = pool.submit(clone_due, ctx, later, threading.Event(), {})
        try:
            sweep.result(timeout=5)
        finally:
            holder.commit()
    kept = [json.loads(key) for key, _ in copy.pending(engine, "", 9)]
    assert sorted(kept) == ([[held], [other]] if registers else [[held]])


def test_maintenance_admits_only_one_worker_and_coalesces_requests(engine_db, monkeypatch):
    from etl_craft.controller import retention

    reached, release = threading.Event(), threading.Event()
    calls = []

    def work(*args):
        calls.append(args[1])
        reached.set()
        assert release.wait(timeout=10)

    ctx = OperationContext(engine_db.engine, engine_db.config, Actor("service", ActorKind.SERVICE))
    monkeypatch.setattr(retention, "maintain", work)
    schedule = retention.RetentionSchedule()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    stop = threading.Event()
    try:
        schedule.refresh(ctx, now, stop)
        assert reached.wait(timeout=10)
        for minutes in range(1, 100):
            schedule.refresh(ctx, now + timedelta(minutes=minutes), stop)
        assert len(calls) == 1
    finally:
        release.set()
        schedule.close()
