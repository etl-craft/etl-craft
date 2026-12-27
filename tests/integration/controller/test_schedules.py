"""Durable catch-up, overlap policy, guarded admission and timezone run dates."""

import signal
from dataclasses import replace
from datetime import UTC, date, datetime

import pytest
from sqlalchemy import text

from etl_craft.controller.schedules import Schedules
from etl_craft.controller.supervisor import WorkingSet
from etl_craft.core.actor import SYSTEM_ACTOR, Actor, ActorKind
from etl_craft.core.enums import ApiRole
from etl_craft.core.errors import StaleTransitionError
from etl_craft.engine import runlog, transitions
from etl_craft.execution.run_start import init_pipeline_run
from etl_craft.services.operations import OperationContext
from etl_craft.services.validate import validate
from fixtures.metadata import add_pipeline, start_run
from fixtures.requests import refused_runs

NOW = datetime(2026, 1, 4, 12, tzinfo=UTC)


def configure(db, *, policy="SKIP", catchup="Y", zone="UTC", start="2026-01-02"):
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "SCHEDULED")
        conn.execute(
            text(
                "UPDATE CFG_PIPELINES SET RUN_SCHEDULE='@daily', CATCHUP=:catchup, "
                "MAX_CATCHUP_RUNS=2, OVERLAP_POLICY=:policy, SCHEDULE_TIMEZONE=:zone, "
                "SCHEDULE_START_DATE=:start WHERE PIPELINE_ID=:id"
            ),
            {"catchup": catchup, "policy": policy, "zone": zone, "start": start, "id": pipeline},
        )
    return pipeline, OperationContext(
        db.engine, db.config, Actor("scheduler", ActorKind.SERVICE), role=ApiRole.ADMIN
    )


def test_three_missed_ticks_keep_two_and_leave_no_row_for_the_third_across_restarts(engine_db):
    _, ctx = configure(engine_db)
    Schedules().refresh(ctx, NOW)
    Schedules().refresh(ctx, NOW)
    with ctx.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT STATUS AS status, RUN_KEY AS run_key, STARTED_BY_KIND AS actor_kind FROM "
                "AUD_PIPELINES_RUN_LOG ORDER BY PIPELINE_RUN_ID"
            )
        ).all()
        reasons = (
            conn.execute(
                text("SELECT REASON AS reason FROM AUD_RUN_INTERVENTIONS ORDER BY INTERVENTION_ID")
            )
            .scalars()
            .all()
        )
    # The tick beyond the catch-up count starts nothing and leaves no run row.
    assert [r.status for r in rows] == ["QUEUED", "QUEUED"]
    assert len({r.run_key for r in rows}) == 2
    assert all(r.actor_kind == "SERVICE" for r in rows)
    assert reasons == ["scheduled tick", "scheduled tick"]
    assert len(WorkingSet().refresh(ctx)) == 1


@pytest.mark.parametrize(
    "column,value,expected",
    [
        ("RUN_SCHEDULE", "at noon", "RUN_SCHEDULE='at noon': expected five fields"),
        ("SCHEDULE_TIMEZONE", "Mars/Base", "timezone='Mars/Base': expected an IANA name"),
    ],
)
def test_a_wrong_schedule_stops_only_its_own_pipeline(engine_db, caplog, column, value, expected):
    with engine_db.engine.begin() as conn:
        wrong = add_pipeline(conn, "WRONG")
        conn.execute(
            text("UPDATE CFG_PIPELINES SET RUN_SCHEDULE='@daily' WHERE PIPELINE_ID=:id"),
            {"id": wrong},
        )
        conn.execute(
            text(f"UPDATE CFG_PIPELINES SET {column}=:value WHERE PIPELINE_ID=:id"),
            {"value": value, "id": wrong},
        )
    pipeline, ctx = configure(engine_db)
    schedules = Schedules()
    schedules.refresh(ctx, NOW)
    schedules.refresh(ctx, NOW)
    with ctx.engine.connect() as conn:
        runs = conn.execute(text("SELECT PIPELINE_ID FROM AUD_PIPELINES_RUN_LOG")).scalars()
        assert set(runs) == {pipeline}
        ((refused, _, reason),) = refused_runs(conn)
    assert refused == wrong and expected in reason
    (said,) = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert said.startswith("pipeline WRONG: no scheduled runs; ") and expected in said


def test_a_wrong_schedule_that_comes_back_is_recorded_again(engine_db):
    pipeline, ctx = configure(engine_db)
    schedules = Schedules()

    def recorded(table, column, value):
        with ctx.engine.begin() as conn:
            conn.execute(text(f"UPDATE {table} SET {column}=:value"), {"value": value})
        for _ in range(2):
            schedules.refresh(ctx, NOW)
        with ctx.engine.connect() as conn:
            refused = refused_runs(conn)
        assert {row[0] for row in refused} <= {pipeline}
        return len(refused)

    schedule = "CFG_PIPELINES", "RUN_SCHEDULE"
    allowed = "CFG_PROJECTS", "ALLOWED_AUTO_RESTARTS"
    counts = [
        recorded(*setting, value)
        for setting, value in [
            (schedule, "at noon"),
            (schedule, "@daily"),
            (schedule, "at noon"),
            (schedule, None),
            (schedule, "at noon"),
            (allowed, "FOO"),
            (allowed, "NONE"),
            (allowed, "FOO"),
        ]
    ]
    assert counts == [1, 1, 2, 2, 3, 4, 4, 5]


def second_project(conn):
    return conn.execute(
        text(
            "INSERT INTO CFG_PROJECTS (PROJECT_CODE,PROJECT_NAME,DEFAULT_POOL) "
            "VALUES ('second','Second','default') RETURNING PROJECT_ID AS project_id"
        )
    ).scalar_one()


def test_the_same_wrong_schedule_in_two_projects_is_recorded_for_each(engine_db):
    with engine_db.engine.begin() as conn:
        wrong = [
            add_pipeline(conn, "WRONG"),
            add_pipeline(conn, "WRONG", project_id=second_project(conn)),
        ]
        conn.execute(text("UPDATE CFG_PIPELINES SET RUN_SCHEDULE='at noon'"))
    _, ctx = configure(engine_db)
    Schedules().refresh(ctx, NOW)
    with ctx.engine.connect() as conn:
        assert [pipeline for pipeline, _, _ in refused_runs(conn)] == wrong


def test_skip_overlap_starts_nothing_and_does_not_fire_the_tick_late(engine_db):
    """A tick due while the run is active leaves no run row; the cursor moves past it."""
    pipeline, ctx = configure(engine_db, policy="SKIP", start="2026-01-04")
    with ctx.engine.begin() as conn:
        active = start_run(conn, pipeline)
    Schedules().refresh(ctx, NOW)
    scheduled = text("SELECT COUNT(*) FROM AUD_PIPELINES_RUN_LOG WHERE TRIGGER_KIND='SCHEDULE'")
    with ctx.engine.begin() as conn:
        assert conn.execute(scheduled).scalar_one() == 0
        cursor = conn.execute(
            text("SELECT LAST_TICK_KEY AS tick FROM AUD_SCHEDULE_CURSORS WHERE PIPELINE_ID=:p"),
            {"p": pipeline},
        ).scalar_one()
        assert cursor.startswith("schedule:")
        transitions.finish_run(conn, active, "SUCCESS", SYSTEM_ACTOR)
    # The active run has ended: the tick it overlapped is not started late.
    Schedules().refresh(ctx, NOW)
    with ctx.engine.connect() as conn:
        assert conn.execute(scheduled).scalar_one() == 0


def test_queue_overlap_records_the_tick_without_creating_an_active_sibling(engine_db):
    pipeline, ctx = configure(engine_db, policy="QUEUE", start="2026-01-04")
    with ctx.engine.begin() as conn:
        active = start_run(conn, pipeline)
    Schedules().refresh(ctx, NOW)
    with ctx.engine.begin() as conn:
        scheduled = conn.execute(
            text(
                "SELECT PIPELINE_RUN_ID AS pipeline_run_id, STATUS AS status FROM "
                "AUD_PIPELINES_RUN_LOG WHERE TRIGGER_KIND='SCHEDULE'"
            )
        ).one()
        assert scheduled.status == "QUEUED"
        with pytest.raises(StaleTransitionError):
            transitions.admit_run(conn, scheduled.pipeline_run_id, SYSTEM_ACTOR)
        transitions.finish_run(conn, active, "SUCCESS", SYSTEM_ACTOR)
        transitions.admit_run(conn, scheduled.pipeline_run_id, SYSTEM_ACTOR)
        assert (
            conn.execute(
                text("SELECT COUNT(*) FROM AUD_PIPELINES_RUN_LOG WHERE STATUS='IN-PROGRESS'")
            ).scalar_one()
            == 1
        )


def test_no_catchup_keeps_latest_tick_and_logical_date_uses_schedule_timezone(engine_db):
    _, ctx = configure(engine_db, catchup="N", zone="Pacific/Kiritimati")
    Schedules().refresh(ctx, NOW)
    with ctx.engine.connect() as conn:
        queued = conn.execute(
            text(
                "SELECT RUN_KEY AS run_key, RUN_DATE AS run_date FROM AUD_PIPELINES_RUN_LOG WHERE "
                "STATUS='QUEUED'"
            )
        ).one()
        assert queued.run_key == "schedule:2026-01-04T10:00:00+00:00"
        assert str(queued.run_date) == "2026-01-05"
        # The three earlier missed ticks leave no run rows; the cursor moves past them.
        assert (
            conn.execute(
                text("SELECT COUNT(*) FROM AUD_PIPELINES_RUN_LOG WHERE STATUS='SKIPPED'")
            ).scalar_one()
            == 0
        )
        assert (
            conn.execute(
                text("SELECT LAST_TICK_KEY AS tick FROM AUD_SCHEDULE_CURSORS")
            ).scalar_one()
            < queued.run_key
        )


def test_server_creates_and_finishes_a_scheduled_run(cli_project):
    p = cli_project
    today = datetime.now(UTC).date()
    with p.engine.begin() as conn:
        conn.execute(
            text("UPDATE CFG_PIPELINES SET RUN_SCHEDULE='@daily', SCHEDULE_START_DATE=:today"),
            {"today": today},
        )
    code, output = p.run("deploy")
    assert code == 0, output
    server = p.start("controller")
    p.wait_for(
        "SELECT COUNT(*) FROM AUD_PIPELINES_RUN_LOG "
        "WHERE TRIGGER_KIND='SCHEDULE' AND STATUS='SUCCESS'",
        expected=1,
        timeout=20,
    )
    server.signal(signal.SIGTERM)
    assert server.wait() == 0, server.output
    with p.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM AUD_TASK_ATTEMPTS")).scalar_one() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM AUD_PIPELINES_RUN_LOG")).scalar_one() == 1


def test_default_manual_run_date_uses_project_timezone_without_changing_audit_time(
    cli_project, monkeypatch
):
    p = cli_project
    fixed = datetime(2026, 1, 1, 0, 10, tzinfo=UTC)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed.astimezone(tz)

    monkeypatch.setattr(runlog, "datetime", FrozenDatetime)
    config = replace(p.config, timezone="Pacific/Honolulu")
    assert runlog.today(config.timezone) == date(2025, 12, 31)
    result = init_pipeline_run(p.engine, config, "P")
    with p.engine.connect() as conn:
        row = conn.execute(
            text("SELECT RUN_DATE AS run_date, START_DATE AS start_date FROM AUD_PIPELINES_RUN_LOG")
        ).one()
    assert str(row.run_date) == "2025-12-31"
    assert result.pipeline_run_id is not None
    assert str(row.start_date).startswith(datetime.now(UTC).date().isoformat())
    from etl_craft.execution.interventions import record_stand_in_run

    with p.engine.begin() as conn:
        transitions.finish_run(conn, result.pipeline_run_id, "SUCCESS", SYSTEM_ACTOR)
    stand_in = record_stand_in_run(p.engine, config, "P", "SUCCESS", "external completion")
    with p.engine.connect() as conn:
        assert (
            str(
                conn.execute(
                    text("SELECT RUN_DATE FROM AUD_PIPELINES_RUN_LOG WHERE PIPELINE_RUN_ID=:id"),
                    {"id": stand_in.pipeline_run_id},
                ).scalar_one()
            )
            == "2025-12-31"
        )


def test_validation_reports_bad_cron_and_zone(cli_project):
    p = cli_project
    with p.engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE CFG_PIPELINES SET RUN_SCHEDULE='0 0 30 FEB *', "
                "SCHEDULE_TIMEZONE='missing/zone'"
            )
        )
    report = validate(p.engine, p.config)
    messages = [f.message for f in report.findings]
    assert any("RUN_SCHEDULE" in m for m in messages)
    assert any("SCHEDULE_TIMEZONE" in m for m in messages)


def test_a_queued_scheduled_run_can_be_cancelled_before_admission(cli_project):
    p = cli_project
    with p.engine.begin() as conn:
        run_id = transitions.create_run(
            conn,
            p.pipeline_id,
            SYSTEM_ACTOR,
            trigger_kind="SCHEDULE",
            run_key="schedule:test-cancel",
            status="QUEUED",
        )
    code, output = p.run(
        "abort",
        "--pipeline-code",
        "P",
        "--run-id",
        str(run_id),
        "--reason",
        "stop queued schedule",
    )
    assert code == 0, output
    p.wait_for("SELECT STATUS FROM AUD_PIPELINES_RUN_LOG", expected="CANCELLED")


def test_sqlite_catchup_bound_requires_a_positive_whole_number(engine_db):
    from sqlalchemy.exc import IntegrityError

    if engine_db.engine.dialect.name != "sqlite":
        return
    pipeline, _ = configure(engine_db)
    for value in (0, -1, 2.5):
        with engine_db.engine.begin() as conn, pytest.raises(IntegrityError):
            conn.execute(
                text("UPDATE CFG_PIPELINES SET MAX_CATCHUP_RUNS=:value WHERE PIPELINE_ID=:id"),
                {"value": value, "id": pipeline},
            )


def test_allowed_auto_restarts_none_starts_no_scheduled_runs(engine_db):
    _, ctx = configure(engine_db)
    off = replace(ctx, config=replace(ctx.config, allowed_auto_restarts="NONE"))
    Schedules().refresh(off, NOW)
    with ctx.engine.connect() as conn:
        count = conn.execute(text("SELECT COUNT(*) FROM AUD_PIPELINES_RUN_LOG")).scalar_one()
    assert count == 0


def test_a_project_that_allows_no_automatic_start_starts_no_scheduled_runs(engine_db):
    _, ctx = configure(engine_db)
    with ctx.engine.begin() as conn:
        conn.execute(text("UPDATE CFG_PROJECTS SET ALLOWED_AUTO_RESTARTS='NONE'"))
    Schedules().refresh(ctx, NOW)
    with ctx.engine.connect() as conn:
        count = conn.execute(text("SELECT COUNT(*) FROM AUD_PIPELINES_RUN_LOG")).scalar_one()
    assert count == 0


def test_a_project_setting_the_controller_cannot_read_starts_no_scheduled_runs(engine_db):
    pipeline, ctx = configure(engine_db)
    with ctx.engine.begin() as conn:
        conn.execute(text("UPDATE CFG_PROJECTS SET ALLOWED_AUTO_RESTARTS='FOO'"))
    Schedules().refresh(ctx, NOW)  # must not raise
    with ctx.engine.connect() as conn:
        count = conn.execute(text("SELECT COUNT(*) FROM AUD_PIPELINES_RUN_LOG")).scalar_one()
        ((refused, _, reason),) = refused_runs(conn)
    assert count == 0
    assert refused == pipeline and "FOO" in reason


def test_schedule_refresh_selects_each_projects_tick(engine_db):
    from etl_craft.engine.repository.pipelines import current_project_id, selected_project

    _, ctx = configure(engine_db)
    with engine_db.engine.begin() as conn:
        other = second_project(conn)
        pipeline = add_pipeline(conn, "SECOND", project_id=other)
        conn.execute(
            text(
                "UPDATE CFG_PIPELINES SET RUN_SCHEDULE='@daily', "
                "SCHEDULE_START_DATE='2026-01-04' WHERE PIPELINE_ID=:pipeline"
            ),
            {"pipeline": pipeline},
        )
    from sqlalchemy import event

    def check_scope(conn, clause, multiparams, params, options):
        if options.get("etl_craft_query") == "scheduled_tick_exists":
            owning = conn.execute(
                text("SELECT PROJECT_ID AS project_id FROM CFG_PIPELINES WHERE PIPELINE_ID=:id"),
                {"id": params["pipeline_id"]},
            ).scalar_one()
            assert current_project_id() == owning

    event.listen(ctx.engine, "before_execute", check_scope)
    try:
        with selected_project(None):
            Schedules().refresh(ctx, NOW)
    finally:
        event.remove(ctx.engine, "before_execute", check_scope)
    with ctx.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT p.PROJECT_ID AS project_id FROM AUD_PIPELINES_RUN_LOG r "
                "JOIN CFG_PIPELINES p ON p.PIPELINE_ID=r.PIPELINE_ID "
                "WHERE r.TRIGGER_KIND='SCHEDULE'"
            )
        ).all()
    assert {row.project_id for row in rows} == {1, other}
