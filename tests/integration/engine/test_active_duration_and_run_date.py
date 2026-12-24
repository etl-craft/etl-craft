"""Active run duration and scheduled logical instants across every run endpoint."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from etl_craft.core.actor import acting_as
from etl_craft.core.enums import ActionName, AttemptStatus, RunStatus, TriggerKind
from etl_craft.core.errors import RunStateError
from etl_craft.engine import run_creation, transitions
from etl_craft.engine.repository.catalog import fetch_pipeline_runs
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.engine.run_creation import RunCreation
from etl_craft.engine.schedule_ticks import parse_schedule_tick, schedule_key
from fixtures.actions import act
from fixtures.metadata import add_pipeline, add_task, insert, pipeline_project_id, start_run
from fixtures.run_scene import OWNER, seed


def _insert_attempt(conn, task_run_id: int, started_at: datetime, ended_at: datetime) -> int:
    return insert(
        conn,
        "INSERT INTO AUD_TASK_ATTEMPTS (TASK_RUN_ID, ATTEMPT_NUMBER, STATUS, QUEUED_AT, "
        "STARTED_AT, ENDED_AT) VALUES (:task, 1, :status, :started, :started, :ended)",
        "ATTEMPT_ID",
        task=task_run_id,
        status=AttemptStatus.SUCCESS,
        started=started_at,
        ended=ended_at,
    )


def test_active_seconds_with_overlap_and_idle_gap_across_all_endpoints(engine_db):
    """Two overlapping attempts [0..60s], [30..90s] + idle gap [90..300s] + [300..330s] = 120s."""
    t0 = datetime.now(UTC).replace(microsecond=0) - timedelta(minutes=15)
    wall_end = t0 + timedelta(seconds=600)
    expected_active = 120.0

    ctx, _, _ = seed(engine_db.engine, engine_db.config)
    with acting_as(OWNER), engine_db.engine.begin() as conn:
        pipeline_id = add_pipeline(conn, "ALPHA")
        t1 = add_task(conn, pipeline_id, "EXTRACT")
        t2 = add_task(conn, pipeline_id, "TRANSFORM")
        t3 = add_task(conn, pipeline_id, "LOAD")
        run_id = start_run(conn, pipeline_id)
        tr1 = transitions.find_or_create_task_run(conn, t1, run_id).task_run_id
        tr2 = transitions.find_or_create_task_run(conn, t2, run_id).task_run_id
        tr3 = transitions.find_or_create_task_run(conn, t3, run_id).task_run_id
        # Overlapping attempts: [0..60] and [30..90] -> union is 90s; idle gap [90..300];
        # third attempt [300..330] -> +30s = 120s active (vs 600s wall clock).
        _insert_attempt(conn, tr1, t0, t0 + timedelta(seconds=60))
        _insert_attempt(conn, tr2, t0 + timedelta(seconds=30), t0 + timedelta(seconds=90))
        _insert_attempt(conn, tr3, t0 + timedelta(seconds=300), t0 + timedelta(seconds=330))
        for tr in (tr1, tr2, tr3):
            transitions.finish_task_run(conn, tr, status=RunStatus.SUCCESS)
        transitions.finalize_pipeline_run(conn, run_id, RunStatus.SUCCESS, sla_in_hours=None)
        conn.execute(
            text(
                "UPDATE AUD_PIPELINES_RUN_LOG SET START_DATE = :s, END_DATE = :e "
                "WHERE PIPELINE_RUN_ID = :rid"
            ),
            {"s": t0, "e": wall_end, "rid": run_id},
        )

    # 1. Single-run read (public status action)
    single = act(ctx, ActionName.STATUS, pipeline_code="ALPHA", run_id=run_id).run
    assert single.active_seconds == pytest.approx(expected_active, abs=0.01)

    # 2. History endpoint
    history = act(ctx, ActionName.HISTORY, pipeline_code="ALPHA", all=True)
    assert history.entries[0].active_seconds == pytest.approx(expected_active, abs=0.01)

    # 3. Pipeline summaries (RecentRun for monitor / pipeline charts)
    pipelines = act(ctx, ActionName.PIPELINES).pipelines
    alpha = next(p for p in pipelines if p.pipeline_code == "ALPHA")
    assert alpha.recent_runs[0].active_seconds == pytest.approx(expected_active, abs=0.01)

    # 4. Insights (average, longest, day average, latest)
    insights = act(ctx, ActionName.INSIGHTS, pipelines=("ALPHA",))
    panel = next(p for p in insights.per_pipeline if p.pipeline_code == "ALPHA")
    assert panel.average_seconds == pytest.approx(expected_active, abs=0.01)
    assert panel.longest_seconds == pytest.approx(expected_active, abs=0.01)
    assert insights.total.average_seconds == pytest.approx(expected_active, abs=0.01)
    assert insights.total.longest_seconds == pytest.approx(expected_active, abs=0.01)
    latest = next(r for r in insights.latest if r.pipeline_run_id == run_id)
    assert latest.active_seconds == pytest.approx(expected_active, abs=0.01)

    # 5. Catalog runs (RunSummary.active_seconds and .seconds)
    with (
        engine_db.engine.connect() as conn,
        selected_project(pipeline_project_id(conn, pipeline_id)),
    ):
        catalog_runs = fetch_pipeline_runs(conn)["ALPHA"]
    assert catalog_runs[0].active_seconds == pytest.approx(expected_active, abs=0.01)
    assert catalog_runs[0].seconds == pytest.approx(expected_active, abs=0.01)


def test_scheduled_for_matches_tick_and_rejects_malformed_schedule_key(engine_db):
    """Scheduled runs expose their tick instant; manual/backfill omit it; bad keys raise."""
    tick = datetime(2026, 12, 20, 6, 30, 0, tzinfo=UTC)
    ctx, _, _ = seed(engine_db.engine, engine_db.config)
    with acting_as(OWNER), engine_db.engine.begin() as conn:
        pipeline_id = add_pipeline(conn, "SCHED")
        sched_run = run_creation.create(
            conn,
            pipeline_id,
            OWNER,
            RunCreation(
                run_key=schedule_key(tick),
                trigger_kind=TriggerKind.SCHEDULE,
                run_date=tick.date(),
            ),
        )
        transitions.finalize_pipeline_run(conn, sched_run, RunStatus.SUCCESS, sla_in_hours=None)
        manual_run = start_run(conn, pipeline_id, run_date=tick.date())
        transitions.finalize_pipeline_run(conn, manual_run, RunStatus.SUCCESS, sla_in_hours=None)
        backfill_run = start_run(conn, pipeline_id, run_date=tick.date(), backfill=True)
        transitions.finalize_pipeline_run(conn, backfill_run, RunStatus.SUCCESS, sla_in_hours=None)
        bad_run = run_creation.create(
            conn,
            pipeline_id,
            OWNER,
            RunCreation(
                run_key="schedule:not-an-instant",
                trigger_kind=TriggerKind.SCHEDULE,
                run_date=tick.date(),
            ),
        )

    assert (
        act(ctx, ActionName.STATUS, pipeline_code="SCHED", run_id=sched_run).run.scheduled_for
        == tick
    )
    assert (
        act(ctx, ActionName.STATUS, pipeline_code="SCHED", run_id=manual_run).run.scheduled_for
        is None
    )
    assert (
        act(ctx, ActionName.STATUS, pipeline_code="SCHED", run_id=backfill_run).run.scheduled_for
        is None
    )
    with pytest.raises(RunStateError) as exc:
        act(ctx, ActionName.STATUS, pipeline_code="SCHED", run_id=bad_run)
    assert str(bad_run) in str(exc.value)
    assert "schedule:not-an-instant" in str(exc.value)

    with pytest.raises(RunStateError) as direct:
        parse_schedule_tick("schedule:broken", run_id=99, trigger_kind=TriggerKind.SCHEDULE)
    assert "99" in str(direct.value)
    assert "schedule:broken" in str(direct.value)
