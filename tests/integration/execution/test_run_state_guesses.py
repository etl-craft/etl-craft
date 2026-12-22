"""Run-state guesses: cancel checks raise, admissions carry the winner, reconcile ends rules."""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import duckdb
import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from etl_craft.config import ConnectionProfile
from etl_craft.core.actor import current_actor
from etl_craft.core.enums import AttemptStatus, AuthMode, Handler, RunStatus
from etl_craft.core.errors import EngineDbError, ExitCode, RunStateError, StaleTransitionError
from etl_craft.core.graph import build_graph
from etl_craft.engine import runlog, transitions
from etl_craft.engine.repository.dependencies import fetch_pipeline_graph
from etl_craft.engine.task_store import LocalTaskStore
from etl_craft.execution import child
from etl_craft.execution.attempt_types import ChildOptions
from etl_craft.execution.gates import Clock
from etl_craft.execution.pools import Capacity, ExecutionHandle, HandleState, HandleStatus
from etl_craft.execution.reconcile import reconcile
from etl_craft.execution.run_start import StartOptions, init_pipeline_run, start_steps
from etl_craft.execution.run_types import drive
from etl_craft.execution.scheduler import Scheduler
from fixtures.metadata import add_pipeline, add_table, add_task, start_run
from fixtures.races import two_at_once

pytestmark = [
    pytest.mark.usefixtures("engine_actor"),
    pytest.mark.usefixtures("selected_default_project"),
]


class _SpyPool:
    name = "local"
    status_reads_engine = False

    def __init__(self) -> None:
        self.dispatched: list[int] = []

    def capacity(self) -> Capacity:
        return Capacity({"python": 1, "warehouse": 1}, {"python": 0, "warehouse": 0})

    def status(self, handle: ExecutionHandle) -> HandleStatus:
        return HandleStatus(handle, HandleState.RUNNING)

    def start(self, task_id: int, *_args: object, **_kwargs: object) -> ExecutionHandle:
        self.dispatched.append(task_id)
        return ExecutionHandle("local", len(self.dispatched))


def test_cancel_check_engine_error_surfaces_outage_instead_of_continuing(engine_db, monkeypatch):
    engine = engine_db.engine
    with engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        task = add_task(conn, pipeline, "step", Handler.PYTHON, SCRIPT_FILE="python_scripts/s.py")
        run = start_run(conn, pipeline)
        data = fetch_pipeline_graph(conn, pipeline)
    now = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
    pool = _SpyPool()

    def make_scheduler(outage_seconds: int) -> Scheduler:
        cfg = replace(
            engine_db.config,
            limits=replace(engine_db.config.limits, engine_db_outage_seconds=outage_seconds),
        )
        return Scheduler(
            engine,
            cfg,
            "P",
            pipeline,
            run,
            {task: "step"},
            build_graph(data.tasks, data.same_pipeline_edges),
            force=False,
            clock=Clock(now=lambda: now),
            child=ChildOptions(),
            pool=pool,
            paused=lambda: False,
            settle=lambda *_: [],
        )

    def broken_status(_conn, _run_id):
        raise OperationalError("SELECT STATUS", {}, Exception("engine db connection dropped"))

    monkeypatch.setattr(runlog, "fetch_pipeline_run_status", broken_status)

    scheduler = make_scheduler(outage_seconds=60)
    assert scheduler.step_riding_outages() is False
    assert scheduler.outage.started is not None
    assert pool.dispatched == []

    exhausted = make_scheduler(outage_seconds=0)
    with pytest.raises(EngineDbError, match="engine db connection dropped"):
        exhausted.step_riding_outages()
    assert pool.dispatched == []


@pytest.mark.chaos
def test_concurrent_exclusive_admissions_carry_winner_without_reread(engine_db, monkeypatch):
    db = engine_db
    with db.engine.begin() as conn:
        pipeline_a = add_pipeline(conn, "P_QUEUED")
        pipeline_b = add_pipeline(conn, "P_DIRECT")

    # Path A: queued exclusive admission through init_pipeline_run.
    in_admit = 0
    rereads_outside_admit = 0
    seen_winner_ids: list[int | None] = []
    real_admit = transitions.admit_run
    real_fetch = runlog.fetch_exclusive_run_id

    def tracked_fetch(conn, pid):
        nonlocal rereads_outside_admit
        if in_admit == 0:
            rereads_outside_admit += 1
        return real_fetch(conn, pid)

    def tracked_admit(conn, run_id, actor):
        nonlocal in_admit
        in_admit += 1
        try:
            return real_admit(conn, run_id, actor)
        except StaleTransitionError as error:
            seen_winner_ids.append(error.winner_run_id)
            raise
        finally:
            in_admit -= 1

    monkeypatch.setattr(runlog, "fetch_exclusive_run_id", tracked_fetch)
    monkeypatch.setattr(transitions, "admit_run", tracked_admit)

    def initialize(key: str):
        try:
            return init_pipeline_run(
                db.engine, db.config, "P_QUEUED", selector=runlog.RunSelector(run_key=key)
            )
        except RunStateError as error:
            return error

    results = two_at_once(
        lambda: initialize("first"),
        lambda: initialize("second"),
        at="etl_craft.execution.run_start.check_gate_now",
    )
    winners = [r for r in results if not isinstance(r, RunStateError)]
    refused = [r for r in results if isinstance(r, RunStateError)]
    assert len(winners) == len(refused) == 1
    winner_id = winners[0].pipeline_run_id
    assert f"pipeline_run_id={winner_id}" in str(refused[0])
    assert seen_winner_ids == [winner_id]
    assert rereads_outside_admit == 0

    # Path B: direct exclusive creation without a queued row (check_gate=False).
    direct_fetches = 0

    def count_direct_fetch(conn, pid):
        nonlocal direct_fetches
        direct_fetches += 1
        return real_fetch(conn, pid)

    monkeypatch.setattr(runlog, "fetch_exclusive_run_id", count_direct_fetch)
    clock = Clock(now=lambda: datetime(2026, 12, 22, 12, 0, tzinfo=UTC))

    def start_direct():
        try:
            return drive(
                start_steps(
                    db.engine,
                    db.config,
                    "P_DIRECT",
                    pipeline_b,
                    clock,
                    StartOptions(check_gate=False),
                ),
                clock,
            )
        except RunStateError as error:
            return error

    direct_results = two_at_once(
        start_direct,
        start_direct,
        at="etl_craft.engine.runlog.today",
    )
    direct_winners = [r for r in direct_results if not isinstance(r, RunStateError)]
    direct_refused = [r for r in direct_results if isinstance(r, RunStateError)]
    assert len(direct_winners) == len(direct_refused) == 1
    direct_winner_id = direct_winners[0][0]
    assert f"pipeline_run_id={direct_winner_id}" in str(direct_refused[0])
    assert direct_fetches == 0
    with db.engine.connect() as conn:
        active = (
            conn.execute(
                text(
                    "SELECT PIPELINE_RUN_ID FROM AUD_PIPELINES_RUN_LOG "
                    "WHERE PIPELINE_ID = :pid AND STATUS = 'IN-PROGRESS'"
                ),
                {"pid": pipeline_b},
            )
            .scalars()
            .all()
        )
        assert active == [direct_winner_id]
        queued_active = (
            conn.execute(
                text(
                    "SELECT PIPELINE_RUN_ID FROM AUD_PIPELINES_RUN_LOG "
                    "WHERE PIPELINE_ID = :pid AND STATUS = 'IN-PROGRESS'"
                ),
                {"pid": pipeline_a},
            )
            .scalars()
            .all()
        )
        assert queued_active == [winner_id]


def test_failed_rule_ending_is_recorded_and_reconcile_ends_orphaned_rule_run(
    engine_db, tmp_path, monkeypatch, caplog
):
    db = engine_db
    warehouse_file = tmp_path / "rules.duckdb"
    with duckdb.connect(str(warehouse_file)) as wh:
        wh.execute("CREATE TABLE main.orders (order_id INTEGER, pipeline_run_id BIGINT)")
        wh.execute("INSERT INTO main.orders VALUES (1, 1)")

    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P_RULES")
        task = add_task(conn, pipeline, "check_orders", Handler.BUSINESS_RULES)
        target_id = add_table(conn, "main.orders")
        conn.execute(
            text(
                "INSERT INTO CFG_BUSINESS_RULES ("
                "PIPELINE_ID, TASK_ID, BUSINESS_RULE_NAME, TARGET_TABLE_ID, "
                "BUSINESS_RULE_KEY_COLUMN, BUSINESS_RULE_SQL, BUSINESS_RULE_TYPE, "
                "BUSINESS_RULE_LEVEL, SEQUENCE_NUMBER, ACTIVE_FLAG"
                ") VALUES ("
                ":pipeline_id, :task_id, 'broken_rule', :target_id, 'order_id', "
                "'SELECT order_id FROM $$rows_in_scope WHERE no_such_column = 1', "
                "'REJECT', 'ROW', 1, 'Y'"
                ")"
            ),
            {"pipeline_id": pipeline, "task_id": task, "target_id": target_id},
        )
        run_id = start_run(conn, pipeline)
        task_run_id = transitions.find_or_create_task_run(conn, task, run_id).task_run_id
        attempt_id = transitions.queue_attempt(conn, task_run_id, current_actor())
        owner = "test-owner"
        transitions.claim_attempt(
            conn,
            attempt_id,
            current_actor(),
            owner=owner,
            lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )

    config_with_wh = replace(
        db.config,
        warehouse=ConnectionProfile(
            section="Warehouse",
            name="duckdb",
            jdbc_url=f"jdbc:duckdb:{warehouse_file}",
            user="",
            schema="main",
            auth_mode=AuthMode.NONE,
        ),
    )
    monkeypatch.setattr(child, "load_config", lambda _path: config_with_wh)
    real_end_rule = LocalTaskStore.end_rule

    def failing_end_rule(self, ending):
        if ending.status == RunStatus.FAILED:
            raise OperationalError(
                "UPDATE AUD_BUSINESS_RULES_RUN_LOG", {}, Exception("engine db lost on end_rule")
            )
        return real_end_rule(self, ending)

    monkeypatch.setattr(LocalTaskStore, "end_rule", failing_end_rule)

    with caplog.at_level(logging.ERROR, logger="etl_craft"):
        exit_code = child.main(
            [
                "--config",
                str(tmp_path / "unused.yml"),
                "--task-run-id",
                str(task_run_id),
                "--attempt-id",
                str(attempt_id),
                "--owner-id",
                owner,
            ]
        )

    assert exit_code == ExitCode.HANDLER
    with db.engine.connect() as conn:
        rule_row = conn.execute(
            text(
                "SELECT BUSINESS_RULE_RUN_ID AS id, STATUS AS status, END_DATE AS end_date "
                "FROM AUD_BUSINESS_RULES_RUN_LOG WHERE TASK_RUN_ID = :task_run_id"
            ),
            {"task_run_id": task_run_id},
        ).one()
        attempt_row = conn.execute(
            text(
                "SELECT STATUS AS status, ERROR_MESSAGE AS error_message "
                "FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID = :attempt_id"
            ),
            {"attempt_id": attempt_id},
        ).one()
        task_row = conn.execute(
            text(
                "SELECT STATUS AS status, ERROR_MESSAGE AS error_message "
                "FROM AUD_TASK_RUN_LOG WHERE TASK_RUN_ID = :task_run_id"
            ),
            {"task_run_id": task_run_id},
        ).one()

    assert rule_row.status == RunStatus.IN_PROGRESS
    assert rule_row.end_date is None
    assert attempt_row.status == AttemptStatus.FAILED
    assert task_row.status == RunStatus.FAILED
    expected_marker = f"failed to record FAILED rule run business_rule_run_id={rule_row.id}"
    assert expected_marker in (attempt_row.error_message or "")
    assert "engine db lost on end_rule" in (attempt_row.error_message or "")
    assert expected_marker in (task_row.error_message or "")
    assert any(
        f"business_rule_run_id={rule_row.id}" in rec.getMessage()
        and "engine db lost on end_rule" in rec.getMessage()
        for rec in caplog.records
    )

    # Reconcile ends the orphaned IN-PROGRESS rule run whose attempt already ended.
    monkeypatch.undo()
    report = reconcile(db.engine, pipeline_id=pipeline)
    assert rule_row.id in report.rule_runs
    with db.engine.connect() as conn:
        reconciled = conn.execute(
            text(
                "SELECT STATUS AS status, END_DATE AS end_date "
                "FROM AUD_BUSINESS_RULES_RUN_LOG WHERE BUSINESS_RULE_RUN_ID = :id"
            ),
            {"id": rule_row.id},
        ).one()
    assert reconciled.status == RunStatus.FAILED
    assert reconciled.end_date is not None
