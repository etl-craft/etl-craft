"""Schedule previews list exactly the ticks the controller records, with DST and holidays."""

from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text

from etl_craft.controller.schedules import Schedules
from etl_craft.core.actor import Actor, ActorKind, acting_as
from etl_craft.core.enums import ApiRole
from etl_craft.core.time import as_utc
from etl_craft.engine.runlog import as_date
from etl_craft.services.operations import OperationContext
from etl_craft.services.operations.schedule_preview import SchedulePreviewInput, preview
from fixtures.metadata import add_pipeline

pytestmark = pytest.mark.usefixtures("selected_default_project")

OWNER = Actor("owner", ActorKind.USER)
BEFORE = datetime(2026, 3, 6, 12, tzinfo=UTC)
AFTER = datetime(2026, 3, 12, 12, tzinfo=UTC)


def configure(db, *, zone, expr, policy="SKIP", holiday=None):
    with acting_as(OWNER), db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "PREVIEWED")
        calendar = None
        if holiday is not None:
            calendar = conn.execute(
                text(
                    "INSERT INTO CFG_CALENDARS (PROJECT_ID, CALENDAR_CODE, WEEKEND_DAYS) "
                    "VALUES (1, 'ops', 'SAT|SUN') RETURNING CALENDAR_ID"
                )
            ).scalar_one()
            conn.execute(
                text(
                    "INSERT INTO CFG_CALENDAR_HOLIDAYS (CALENDAR_ID, HOLIDAY_DATE, HOLIDAY_NAME) "
                    "VALUES (:c, :day, 'closing')"
                ),
                {"c": calendar, "day": holiday},
            )
        conn.execute(
            text(
                "UPDATE CFG_PIPELINES SET RUN_SCHEDULE=:expr, SCHEDULE_TIMEZONE=:zone, "
                "SCHEDULE_START_DATE='2026-03-06', CATCHUP='Y', MAX_CATCHUP_RUNS=20, "
                "OVERLAP_POLICY='QUEUE', CALENDAR_ID=:calendar, NON_BUSINESS_DAY=:policy "
                "WHERE PIPELINE_ID=:id"
            ),
            {"expr": expr, "zone": zone, "calendar": calendar, "policy": policy, "id": pipeline},
        )
    return OperationContext(db.engine, db.config, OWNER, role=ApiRole.ADMIN)


@pytest.mark.parametrize(
    ("zone", "expr", "policy", "holiday"),
    [
        # 02:30 does not exist on 2026-03-08 in New York: the tick fires at the next valid minute.
        ("America/New_York", "30 2 * * *", "SKIP", None),
        ("UTC", "0 6 * * 1-5", "SKIP", date(2026, 3, 9)),
        ("UTC", "0 6 * * 1-5", "NEXT_BUSINESS_DAY", date(2026, 3, 9)),
    ],
)
def test_a_preview_lists_the_ticks_the_controller_records(engine_db, zone, expr, policy, holiday):
    ctx = configure(engine_db, zone=zone, expr=expr, policy=policy, holiday=holiday)
    with engine_db.engine.connect() as conn:
        shown = preview(
            conn, ctx, SchedulePreviewInput(pipeline_code="PREVIEWED", limit=20), BEFORE
        )
    expected = [
        (o.at, o.run_date, o.skipped is not None) for o in shown.occurrences if o.at <= AFTER
    ]
    assert shown.timezone == zone and expected
    Schedules().refresh(OperationContext(engine_db.engine, engine_db.config, Actor(
        "scheduler", ActorKind.SERVICE), role=ApiRole.ADMIN), AFTER)  # fmt: skip
    with engine_db.engine.connect() as conn:
        recorded = conn.execute(
            text(
                "SELECT RUN_KEY AS run_key, RUN_DATE AS run_date, STATUS AS status "
                "FROM AUD_PIPELINES_RUN_LOG WHERE TRIGGER_KIND='SCHEDULE' ORDER BY RUN_KEY"
            )
        ).all()
    actual = [
        (as_utc(datetime.fromisoformat(r.run_key.removeprefix("schedule:"))), as_date(r.run_date),
         r.status == "SKIPPED")
        for r in recorded
        if as_utc(datetime.fromisoformat(r.run_key.removeprefix("schedule:"))) > BEFORE
    ]  # fmt: skip
    assert actual == expected
    if zone == "America/New_York":
        assert [o.local[11:16] for o in shown.occurrences[:4]] == [
            "02:30",
            "03:00",
            "02:30",
            "02:30",
        ]
    if holiday is not None:
        # SKIP lists the closed day with its reason; NEXT_BUSINESS_DAY runs nothing on it.
        closed = [o for o in shown.occurrences if o.run_date == holiday]
        if policy == "SKIP":
            assert [o.skipped for o in closed] == [
                "calendar ops: 2026-03-09 is a holiday (closing)"
            ]
        else:
            assert closed == []


def test_a_paused_or_unscheduled_pipeline_says_so(engine_db):
    ctx = configure(engine_db, zone="UTC", expr="0 6 * * *")
    with acting_as(OWNER), engine_db.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO AUD_PIPELINE_PAUSES (PIPELINE_ID, PAUSED_BY, REASON, ACTIVE_RUNS) "
                "SELECT PIPELINE_ID, 'owner', 'vendor outage', 'DRAIN' FROM CFG_PIPELINES "
                "WHERE PIPELINE_CODE='PREVIEWED'"
            )
        )
        add_pipeline(conn, "MANUAL")
    with engine_db.engine.connect() as conn:
        paused = preview(conn, ctx, SchedulePreviewInput(pipeline_code="PREVIEWED"), BEFORE)
        manual = preview(conn, ctx, SchedulePreviewInput(pipeline_code="MANUAL"), BEFORE)
    assert paused.paused is not None and paused.paused.reason == "vendor outage"
    assert len(paused.occurrences) == 10
    assert manual.run_schedule is None and manual.occurrences == ()
