"""Monitor late work: missed starts matched once through catch-up, SLA, pauses and calendars."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from etl_craft.controller.schedules import Schedules
from etl_craft.core.actor import Actor, ActorKind, acting_as
from etl_craft.core.enums import ApiRole
from etl_craft.core.enums_monitor import MonitorBucket, MonitorFacet
from etl_craft.core.errors import UsageError
from etl_craft.core.time import as_utc
from etl_craft.engine import transitions
from etl_craft.services.operations import OperationContext
from etl_craft.services.operations.monitor import build
from etl_craft.services.operations.requests import MonitorInput
from fixtures.metadata import add_pipeline, finish_run, start_run

OWNER = Actor("owner", ActorKind.USER)
SCHEDULER = Actor("scheduler", ActorKind.SERVICE)


def context(db, role=ApiRole.ADMIN, actor=OWNER):
    return OperationContext(db.engine, db.config, actor, role=role)


def scheduled(db, code="HOURLY", *, schedule="0 * * * *"):
    """Add an hourly schedule; return its id and the first whole hour after its definition."""
    with acting_as(OWNER), db.engine.begin() as conn:
        pipeline = add_pipeline(conn, code)
        conn.execute(
            text(
                "UPDATE CFG_PIPELINES SET RUN_SCHEDULE=:schedule, CATCHUP_FLAG='Y', "
                "MAX_CATCHUP_RUNS=2 WHERE PIPELINE_ID=:id"
            ),
            {"schedule": schedule, "id": pipeline},
        )
        defined = conn.execute(
            text("SELECT UPDATED_AT AS at FROM CFG_PIPELINES WHERE PIPELINE_ID=:id"),
            {"id": pipeline},
        ).scalar_one()
    hour = as_utc(defined).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    return pipeline, hour


def view(db, now, request=None, **fields):
    with db.engine.connect() as conn:
        return build(conn, context(db, **fields), request or MonitorInput(), now)


def test_an_outage_shows_missed_starts_until_catch_up_queues_and_starts_them(engine_db):
    _, hour = scheduled(engine_db)
    # Ticks at +0h and +1h are due; +2h is inside its five-minute grace at +2h03.
    now = hour + timedelta(hours=2, minutes=3)
    [row] = view(engine_db, now).rows
    assert (row.bucket, row.facet, row.occurrences) == (
        MonitorBucket.LATE,
        MonitorFacet.MISSED_START,
        2,
    )
    assert (row.since, row.due_at, row.pipeline_run_id) == (hour, hour + timedelta(hours=1), None)
    later = now + timedelta(minutes=3)
    assert view(engine_db, later).rows[0].occurrences == 3
    # The controller returns: it queues the two newest ticks and moves past the oldest, which
    # leaves no run row and is no longer a missed start.
    Schedules().refresh(context(engine_db, actor=SCHEDULER), later)
    rows = view(engine_db, later).rows
    assert [(r.bucket, r.facet) for r in rows] == [
        (MonitorBucket.LATE, MonitorFacet.QUEUED_LATE)
    ] * 2
    assert {r.due_at for r in rows} == {hour + timedelta(hours=1), hour + timedelta(hours=2)}
    # One starts: it leaves Late for Running; the other stays queued late until it starts.
    started = min(r.pipeline_run_id for r in rows)
    with acting_as(SCHEDULER), engine_db.engine.begin() as conn:
        transitions.admit_run(conn, started, SCHEDULER)
    rows = {r.pipeline_run_id: r for r in view(engine_db, later).rows}
    assert rows[started].bucket == MonitorBucket.RUNNING
    assert [r.facet for r in rows.values() if r.pipeline_run_id != started] == [
        MonitorFacet.QUEUED_LATE
    ]


def test_a_tick_skipped_by_the_overlap_policy_is_not_a_missed_start(engine_db):
    pipeline, hour = scheduled(engine_db)
    with acting_as(OWNER), engine_db.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE CFG_PIPELINES SET OVERLAP_POLICY='SKIP', CATCHUP_FLAG='N' WHERE "
                "PIPELINE_ID=:id"
            ),
            {"id": pipeline},
        )
        active = start_run(conn, pipeline)
    # The +0h tick is due while the run is active: the controller skips it, leaving no run.
    now = hour + timedelta(minutes=10)
    Schedules().refresh(context(engine_db, actor=SCHEDULER), now)
    facets = [r.facet for r in view(engine_db, now).rows if r.pipeline_run_id != active]
    assert MonitorFacet.MISSED_START not in facets


def test_paused_edited_and_calendar_closed_schedules_expect_no_start(engine_db):
    _, hour = scheduled(engine_db, "CONTROL")
    paused, _ = scheduled(engine_db, "PAUSED")
    weekdays, _ = scheduled(engine_db, "WEEKDAYS")
    with acting_as(OWNER), engine_db.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO AUD_PAUSES (PIPELINE_ID, PAUSED_BY, REASON, ACTIVE_RUNS) "
                "VALUES (:id, 'owner', 'vendor outage', 'DRAIN')"
            ),
            {"id": paused},
        )
        calendar = conn.execute(
            text(
                "INSERT INTO CFG_CALENDARS (PROJECT_ID, CALENDAR_CODE, WEEKEND_DAYS) "
                "VALUES (1, 'holidays', '') RETURNING CALENDAR_ID"
            )
        ).scalar_one()
        for offset in range(-1, 3):
            conn.execute(
                text(
                    "INSERT INTO CFG_CALENDAR_HOLIDAYS (CALENDAR_ID, HOLIDAY_DATE, HOLIDAY_NAME) "
                    "VALUES (:c, :day, 'closing')"
                ),
                {"c": calendar, "day": (hour + timedelta(days=offset)).date()},
            )
        conn.execute(
            text("UPDATE CFG_PIPELINES SET CALENDAR_ID=:c WHERE PIPELINE_ID=:id"),
            {"c": calendar, "id": weekdays},
        )
    now = hour + timedelta(hours=2, minutes=6)
    rows = view(engine_db, now).rows
    # Holidays close WEEKDAYS' days; PAUSED is paused; only CONTROL missed its starts.
    assert [(r.pipeline_code, r.occurrences) for r in rows] == [("CONTROL", 3)]
    # An edit moves the boundary: ticks before it belong to the previous definition.
    with acting_as(OWNER), engine_db.engine.begin() as conn:
        conn.execute(text("UPDATE CFG_PIPELINES SET SLA_HOURS=4 WHERE PIPELINE_CODE='CONTROL'"))
    edited = view(engine_db, datetime.now(UTC) + timedelta(minutes=1)).rows
    assert [r.pipeline_code for r in edited] == []


def test_an_inactive_calendar_reports_schedule_coverage_unavailable(engine_db):
    pipeline, hour = scheduled(engine_db)
    with acting_as(OWNER), engine_db.engine.begin() as conn:
        calendar = conn.execute(
            text(
                "INSERT INTO CFG_CALENDARS (PROJECT_ID, CALENDAR_CODE, WEEKEND_DAYS, ACTIVE_FLAG) "
                "VALUES (1, 'retired', 'SAT|SUN', 'N') RETURNING CALENDAR_ID"
            )
        ).scalar_one()
        conn.execute(
            text("UPDATE CFG_PIPELINES SET CALENDAR_ID=:c WHERE PIPELINE_ID=:id"),
            {"c": calendar, "id": pipeline},
        )
    [row] = view(engine_db, hour + timedelta(hours=3)).rows
    assert row.facet == MonitorFacet.COVERAGE_UNAVAILABLE
    assert row.detail == "Schedule coverage unavailable: its calendar is missing or inactive"


def test_sla_and_the_latest_whole_run_decide_late_and_failing_rows(engine_db):
    now = datetime.now(UTC) + timedelta(minutes=1)
    with acting_as(OWNER), engine_db.engine.begin() as conn:
        slow = add_pipeline(conn, "SLOW", sla_in_hours=1)
        broken = add_pipeline(conn, "BROKEN")
        mended = add_pipeline(conn, "MENDED")
        running = start_run(conn, slow)
        conn.execute(
            text("UPDATE AUD_PIPELINE_RUNS SET STARTED_AT=:at WHERE PIPELINE_RUN_ID=:id"),
            {"at": now - timedelta(hours=2), "id": running},
        )
        failed = start_run(conn, broken)
        finish_run(conn, failed, "FAILED")
        finish_run(conn, start_run(conn, mended), "FAILED")
        finish_run(conn, start_run(conn, mended), "SUCCESS")
    result = view(engine_db, now)
    rows = {(row.pipeline_code, row.pipeline_run_id): row for row in result.rows}
    assert rows[("SLOW", running)].facet == MonitorFacet.SLA_OVERDUE
    assert rows[("SLOW", running)].due_at == as_utc(now - timedelta(hours=1))
    assert rows[("BROKEN", failed)].bucket == MonitorBucket.FAILING
    assert not any(code == "MENDED" for code, _ in rows)
    assert result.counts == {"FAILING": 1, "LATE": 1, "WAITING": 0, "RUNNING": 0}


def test_a_reader_sees_and_counts_only_pipelines_they_may_view(engine_db):
    _, hour = scheduled(engine_db)
    with engine_db.engine.begin() as conn:
        conn.execute(text("UPDATE CFG_ACCESS_GRANTS SET ACTIVE_FLAG='N'"))
    reader = Actor("reader", ActorKind.USER)
    result = view(engine_db, hour + timedelta(hours=3), role=ApiRole.VIEWER, actor=reader)
    assert result.rows == () and set(result.counts.values()) == {0}


def test_pages_hold_fifty_rows_and_a_changed_filter_restarts(engine_db):
    with acting_as(OWNER), engine_db.engine.begin() as conn:
        for number in range(55):
            start_run(conn, add_pipeline(conn, f"P{number:02d}"))
    now = datetime.now(UTC)
    first = view(engine_db, now)
    assert len(first.rows) == 50 and first.cursor is not None
    second = view(engine_db, now, MonitorInput(cursor=first.cursor))
    assert len(second.rows) == 5 and second.cursor is None
    assert not {r.pipeline_code for r in first.rows} & {r.pipeline_code for r in second.rows}
    with pytest.raises(UsageError, match=r"Filters changed\. Start again from the first page\."):
        view(engine_db, now, MonitorInput(cursor=first.cursor, bucket=MonitorBucket.LATE))
