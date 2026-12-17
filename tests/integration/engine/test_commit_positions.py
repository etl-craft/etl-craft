"""COMMIT_POSITIONS=RUN holds offsets and consumed events until the run ends successfully."""

import pytest
from sqlalchemy import text

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as, current_actor
from etl_craft.core.enums import ActionName, ApiRole, RunStatus
from etl_craft.core.enums_positions import HeldPositionKind, HeldPositionsState
from etl_craft.core.errors import InjectedFaultError, RunRefusedError
from etl_craft.engine import transitions as tr
from etl_craft.engine.repository.events import consumed_files, consumed_keys, record_event
from etl_craft.engine.repository.offsets import StoredOffset, fetch_task_offset
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.services.operations.actions import invoke
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.requests import RunId
from etl_craft.services.validate import validate_on
from fixtures.metadata import add_dependency, add_pipeline, add_task, finish_run, start_run


@pytest.fixture
def scene(engine_db):
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "INGEST")
        source = add_task(conn, pipeline, "land", "PYTHON")
        wait = add_task(conn, pipeline, "objects", "EVENT_WAIT")
        conn.execute(
            text("UPDATE CFG_PIPELINES SET COMMIT_POSITIONS='RUN' WHERE PIPELINE_ID=:id"),
            {"id": pipeline},
        )
    return engine_db, pipeline, source, wait


def read(conn, run, source, wait, offset, key):
    """Land up to ``offset`` and consume event ``key`` under ``run``, both tasks succeeding."""
    landed = tr.find_or_create_task_run(conn, source, run).task_run_id
    tr.finish_task_run(
        conn, landed, status=RunStatus.SUCCESS, offset=StoredOffset("NUMBER", offset)
    )
    waited = tr.find_or_create_task_run(conn, wait, run).task_run_id
    evidence = {"keys": [key], "files": [{"path": f"s3://landing/{key}.json"}]}
    assert record_event(conn, wait, waited, evidence)
    tr.finish_task_run(conn, waited, status=RunStatus.SUCCESS)


def committed(conn, source, wait, key):
    stored = fetch_task_offset(conn, source)
    return (
        None if stored is None else stored.offset_value,
        consumed_keys(conn, wait, [key]),
        consumed_files(conn, wait),
    )


@pytest.mark.parametrize("mode", ["TASK", "RUN"])
def test_positions_commit_at_task_success_or_with_the_run(scene, mode):
    engine_db, pipeline, source, wait = scene
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        conn.execute(
            text("UPDATE CFG_PIPELINES SET COMMIT_POSITIONS=:mode WHERE PIPELINE_ID=:id"),
            {"mode": mode, "id": pipeline},
        )
        run = start_run(conn, pipeline)
        read(conn, run, source, wait, "10", "k1")
        during = committed(conn, source, wait, "k1")
        finish_run(conn, run, RunStatus.SUCCESS)
        after = committed(conn, source, wait, "k1")
    landed = ("10", {"k1"}, {"s3://landing/k1.json"})
    assert during == (landed if mode == "TASK" else (None, set(), set()))
    assert after == landed


@pytest.mark.parametrize("ending", [RunStatus.FAILED, RunStatus.CANCELLED])
def test_a_failed_run_commits_nothing_and_the_next_run_reads_its_range_again(scene, ending):
    engine_db, pipeline, source, wait = scene
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        failed = start_run(conn, pipeline)
        read(conn, failed, source, wait, "10", "k1")
        finish_run(conn, failed, ending)
        assert committed(conn, source, wait, "k1") == (None, set(), set())
        held = conn.execute(
            text("SELECT KIND AS kind FROM AUD_HELD_POSITIONS WHERE PIPELINE_RUN_ID=:run"),
            {"run": failed},
        ).scalars()
        assert sorted(held) == ["EVENT_FILE", "EVENT_KEY", "OFFSET"]
        nxt = start_run(conn, pipeline)
        assert nxt != failed
        read(conn, nxt, source, wait, "10", "k1")
        finish_run(conn, nxt, RunStatus.SUCCESS)
        assert committed(conn, source, wait, "k1") == ("10", {"k1"}, {"s3://landing/k1.json"})


def test_a_failed_run_recovered_first_commits_its_own_positions(scene):
    engine_db, pipeline, source, wait = scene
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        failed = start_run(conn, pipeline)
        read(conn, failed, source, wait, "10", "k1")
        finish_run(conn, failed, RunStatus.FAILED)
        tr.reopen_run(conn, failed, current_actor(), reason="recover")
        finish_run(conn, failed, RunStatus.SUCCESS)
        assert committed(conn, source, wait, "k1") == ("10", {"k1"}, {"s3://landing/k1.json"})


def test_recovery_after_a_later_run_committed_the_range_is_refused(scene):
    engine_db, pipeline, source, wait = scene
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        failed = start_run(conn, pipeline)
        read(conn, failed, source, wait, "10", "k1")
        finish_run(conn, failed, RunStatus.FAILED)
        later = start_run(conn, pipeline)
        read(conn, later, source, wait, "12", "k1")
        finish_run(conn, later, RunStatus.SUCCESS)
    for attempt in ("reopen", "mark"):
        with (
            acting_as(SYSTEM_ACTOR),
            engine_db.engine.begin() as conn,
            pytest.raises(RunRefusedError) as refused,
        ):
            if attempt == "reopen":
                tr.reopen_run(conn, failed, current_actor(), reason="recover")
            else:
                tr.mark_run(conn, failed, RunStatus.SUCCESS, current_actor())
        message = str(refused.value)
        assert f"run {failed}" in message and f"run {later} re-read" in message
        assert f"through run {later}" in message
    with engine_db.engine.connect() as conn:
        assert committed(conn, source, wait, "k1")[0] == "12"


def test_an_ending_that_dies_after_committing_positions_keeps_them_held(scene, monkeypatch):
    engine_db, pipeline, source, wait = scene
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        run = start_run(conn, pipeline)
        read(conn, run, source, wait, "10", "k1")
    monkeypatch.setenv("ETL_CRAFT_FAULT", "pipeline.after_positions")
    with (
        pytest.raises(InjectedFaultError),
        acting_as(SYSTEM_ACTOR),
        engine_db.engine.begin() as conn,
    ):
        finish_run(conn, run, RunStatus.SUCCESS)
    with engine_db.engine.connect() as conn:
        assert committed(conn, source, wait, "k1") == (None, set(), set())
        status = conn.execute(
            text("SELECT STATUS AS status FROM AUD_PIPELINES_RUN_LOG WHERE PIPELINE_RUN_ID=:r"),
            {"r": run},
        ).scalar_one()
        assert status == RunStatus.IN_PROGRESS
    monkeypatch.delenv("ETL_CRAFT_FAULT")
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        finish_run(conn, run, RunStatus.SUCCESS)
        assert committed(conn, source, wait, "k1") == ("10", {"k1"}, {"s3://landing/k1.json"})


def test_held_positions_refuse_updates(scene):
    engine_db, pipeline, source, wait = scene
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        run = start_run(conn, pipeline)
        read(conn, run, source, wait, "10", "k1")
    with (
        pytest.raises(Exception, match="held positions are append-only"),
        acting_as(SYSTEM_ACTOR),
        engine_db.engine.begin() as conn,
    ):
        conn.execute(text("UPDATE AUD_HELD_POSITIONS SET VALUE='99'"))


def test_validate_warns_about_an_append_in_a_run_pipeline(scene):
    engine_db, pipeline, _, _ = scene
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        add_task(
            conn,
            pipeline,
            "append_rows",
            "SQL",
            SQL_ACTION="APPEND_TABLE",
            SELECT_QUERY="SELECT 1 AS id",
            TARGET_OBJECT="main.landed",
        )
        with selected_project(1):
            report = validate_on(conn, engine_db.config, "INGEST")
    warnings = [f.message for f in report.findings if f.where == "INGEST.append_rows"]
    assert any(
        "APPEND_TABLE in a COMMIT_POSITIONS=RUN pipeline" in w and "appends its rows again" in w
        for w in warnings
    ), report.findings


@pytest.mark.parametrize(
    ("kind", "deleted", "via", "warned"),
    [
        ("SUCCESS", "main.landed", False, False),
        ("SUCCESS", "main.landed", True, False),
        ("ALWAYS", "main.landed", False, True),
        ("SUCCESS", "main.other", False, True),
    ],
    ids=["delete-then-append", "through-another-task", "delete-may-fail", "other-target"],
)
def test_validate_accepts_an_append_after_its_delete(scene, kind, deleted, via, warned):
    engine_db, pipeline, _, _ = scene
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        delete = add_task(
            conn,
            pipeline,
            "delete_rows",
            "SQL",
            SQL_ACTION="DELETE_ROWS",
            SELECT_QUERY="SELECT 1 AS id",
            TARGET_OBJECT=deleted,
        )
        append = add_task(
            conn,
            pipeline,
            "append_rows",
            "SQL",
            SQL_ACTION="APPEND_TABLE",
            SELECT_QUERY="SELECT 1 AS id",
            TARGET_OBJECT="main.landed",
        )
        if via:
            middle = add_task(conn, pipeline, "between", "PYTHON")
            add_dependency(conn, pipeline, middle, delete, kind)
            add_dependency(conn, pipeline, append, middle, kind)
        else:
            add_dependency(conn, pipeline, append, delete, kind)
        with selected_project(1):
            report = validate_on(conn, engine_db.config, "INGEST")
    warnings = [f.message for f in report.findings if f.where == "INGEST.append_rows"]
    assert any("appends its rows again" in w for w in warnings) is warned, report.findings


def test_validate_refuses_an_unknown_commit_positions_value(scene):
    engine_db, pipeline, _, _ = scene
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        conn.execute(
            text("UPDATE CFG_PIPELINES SET COMMIT_POSITIONS='RUNS' WHERE PIPELINE_ID=:id"),
            {"id": pipeline},
        )
        with selected_project(1):
            report = validate_on(conn, engine_db.config, "INGEST")
    assert report.failed
    assert any(
        "COMMIT_POSITIONS is 'RUNS'; expected TASK or RUN" in f.message for f in report.findings
    ), report.findings


def run_detail(engine_db, run):
    ctx = OperationContext(engine_db.engine, engine_db.config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    return invoke(ctx, ActionName.RUN_DETAIL, RunId(run_id=run))


@pytest.mark.parametrize(
    ("ending", "state"),
    [
        (None, HeldPositionsState.HELD),
        (RunStatus.SUCCESS, HeldPositionsState.COMMITTED),
        (RunStatus.FAILED, HeldPositionsState.NOT_COMMITTED),
        (RunStatus.CANCELLED, HeldPositionsState.NOT_COMMITTED),
    ],
)
def test_the_run_read_shows_held_positions_and_where_they_stand(scene, ending, state):
    engine_db, pipeline, source, wait = scene
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        run = start_run(conn, pipeline)
        read(conn, run, source, wait, "10", "k1")
        if ending is not None:
            finish_run(conn, run, ending)
    view = run_detail(engine_db, run)
    assert view.positions_state == state
    assert {(p.task_code, p.kind, p.value, p.offset_type) for p in view.held_positions} == {
        ("land", HeldPositionKind.OFFSET, "10", "NUMBER"),
        ("objects", HeldPositionKind.EVENT_KEY, "k1", None),
        ("objects", HeldPositionKind.EVENT_FILE, "s3://landing/k1.json", None),
    }


def test_a_task_mode_run_shows_no_held_positions(scene):
    engine_db, pipeline, source, wait = scene
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        conn.execute(
            text("UPDATE CFG_PIPELINES SET COMMIT_POSITIONS='TASK' WHERE PIPELINE_ID=:id"),
            {"id": pipeline},
        )
        run = start_run(conn, pipeline)
        read(conn, run, source, wait, "10", "k1")
        finish_run(conn, run, RunStatus.FAILED)
    view = run_detail(engine_db, run)
    assert (view.held_positions, view.positions_state) == ((), None)
