"""Alert tasks use source runs and retain sanitized delivery evidence."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.enums import ApiRole, AttemptStatus, ControlAction, RunStatus
from etl_craft.core.errors import ConfigurationError
from etl_craft.engine import transitions
from etl_craft.execution.pools import HandleState
from etl_craft.services.operations.context import OperationContext
from fixtures.metadata import add_dependency, add_pipeline, add_task, start_run
from fixtures.requests import refused_runs
from fixtures.webhook import webhook as webhook


@pytest.fixture
def alerts(engine_db, monkeypatch):
    monkeypatch.setenv("ALERT_URL", "https://receiver.invalid/private-url-token")
    monkeypatch.setenv("ALERT_KEY", "private-signing-key-" + "x" * 32)
    with engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "ALERT_SOURCE")
        data = add_task(conn, pipeline, "load", "PYTHON", SCRIPT_FILE="load.py")
        task = add_task(
            conn,
            pipeline,
            "notify",
            "ALERT",
            ALERT_CHANNEL="ops",
        )
        channel = conn.execute(
            text(
                "INSERT INTO CFG_ALERT_CHANNELS(PROJECT_ID,CHANNEL_NAME,KIND,URL_SECRET,"
                "SIGNING_SECRET,DEFAULT_ALERT_ON) VALUES(1,'ops','WEBHOOK',"
                "'ALERT_URL','ALERT_KEY','FAILURE|SLA_BREACH|LOST|GATE_WAIT_OVER_5') "
                "RETURNING CHANNEL_ID"
            )
        ).scalar_one()
        source = start_run(conn, pipeline)
    ctx = OperationContext(
        engine_db.engine,
        replace(engine_db.config, limits=replace(engine_db.config.limits, enforce_sla=True)),
        SYSTEM_ACTOR,
        role=ApiRole.ADMIN,
        project_id=1,
        project="default",
    )
    return ctx, pipeline, source, task, channel, data


def failed_source(alerts):
    ctx, _pipeline, source, task, _channel, _data = alerts
    with ctx.engine.begin() as conn:
        transitions.finalize_pipeline_run(conn, source, RunStatus.FAILED)
    return ctx, source, task


def test_failure_commits_an_alert_delivery_on_its_run(alerts):
    ctx, source, task = failed_source(alerts)
    with ctx.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT d.PIPELINE_RUN_ID AS run, d.SOURCE_RUN_ID AS source, "
                "d.ENDING_SNAPSHOT AS snapshot, t.TASK_ID AS task, r.STATUS AS status "
                "FROM AUD_ALERT_EVENT_DELIVERIES d "
                "JOIN AUD_TASK_RUN_LOG t ON t.TASK_RUN_ID=d.TASK_RUN_ID "
                "JOIN AUD_PIPELINES_RUN_LOG r ON r.PIPELINE_RUN_ID=d.PIPELINE_RUN_ID "
                "WHERE d.STATUS='ADMITTED'"
            )
        ).one()
        assert row.run == row.source == source
        assert row.task == task
        assert row.snapshot is not None
        assert row.status == RunStatus.FAILED
        assert conn.execute(text("SELECT count(*) FROM AUD_PIPELINES_RUN_LOG")).scalar_one() == 1


def test_sla_lost_and_gate_events_each_admit_once_while_source_is_running(alerts, monkeypatch):
    from etl_craft.services.operations import alert_admission
    from etl_craft.services.operations.alert_admission import admit_pending

    monkeypatch.setattr(alert_admission, "ADMISSION_BATCH", 1, raising=False)
    ctx, _pipeline, source, _task, _channel, data = alerts
    now = datetime(2026, 11, 12, tzinfo=UTC)
    with ctx.engine.begin() as conn:
        transitions.mark_sla_breached(conn, source)
        binding = transitions.find_or_create_task_run(conn, data, source)
        attempt = transitions.queue_attempt(conn, binding.task_run_id, SYSTEM_ACTOR)
        transitions.claim_attempt(
            conn, attempt, SYSTEM_ACTOR, owner="gone", lease_expires_at=now - timedelta(seconds=1)
        )
        transitions.lose_attempt(conn, attempt, SYSTEM_ACTOR, owner="gone")
        conn.execute(
            text(
                "INSERT INTO AUD_GATE_WAITS(PIPELINE_RUN_ID,FIRST_CHECK_AT,NEXT_CHECK_AT,"
                "LOOKS,WAIT_UNTIL,WAIT_KIND) VALUES(:run,:start,:now,1,:end,'DEPENDENCY')"
            ),
            {
                "run": source,
                "start": now - timedelta(minutes=6),
                "now": now,
                "end": now + timedelta(minutes=5),
            },
        )
    with acting_as(SYSTEM_ACTOR):
        batches = [admit_pending(ctx, now) for _ in range(3)]
        assert [len(batch) for batch in batches] == [1, 1, 1]
        assert {run for batch in batches for run in batch} == {source}
        with ctx.engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT TRIGGER AS trigger, ENDING_SNAPSHOT AS snapshot "
                    "FROM AUD_ALERT_EVENT_DELIVERIES"
                )
            ).all()
            assert {row.trigger for row in rows} == {"SLA_BREACH", "LOST", "GATE_WAIT_OVER_5"}
            assert all(row.snapshot is None for row in rows)
        assert admit_pending(ctx, now + timedelta(minutes=1)) == ()


def task_for(ctx, run, task):
    from etl_craft.execution.context import build_task_context

    with ctx.engine.begin() as conn:
        binding = transitions.find_or_create_task_run(conn, task, run)
    return build_task_context(ctx.engine, ctx.config, binding.task_run_id)


def test_delivery_signs_exact_bytes_and_never_records_secrets(alerts, monkeypatch, caplog):
    import hashlib
    import hmac
    import json

    from etl_craft.services.operations import alert_delivery

    ctx, source, task = failed_source(alerts)
    with acting_as(SYSTEM_ACTOR):
        context = task_for(ctx, source, task)
    received = []

    def post(url, body, headers):
        received.append((url, body, headers))
        return 204, None

    monkeypatch.setattr(alert_delivery, "post", post)
    result = alert_delivery.deliver(ctx, context)
    assert result.variables["ALERT_SENT"] is True
    url, body, headers = received[0]
    signed = headers["X-ETL-Craft-Timestamp"].encode() + b"." + body
    expected = hmac.new(
        ("private-signing-key-" + "x" * 32).encode(), signed, hashlib.sha256
    ).hexdigest()
    assert headers["X-ETL-Craft-Signature"] == "v1=" + expected
    assert json.loads(body)["run"]["id"] == source
    with ctx.engine.connect() as conn:
        facts = str(conn.execute(text("SELECT * FROM AUD_ALERT_EVENT_DELIVERIES")).all())
    for value in (url, "private-signing-key-" + "x" * 32):
        assert value not in facts and value not in caplog.text


def test_a_webhook_alert_carries_the_runs_figures_with_absent_and_zero_counts_apart(
    alerts, monkeypatch
):
    import json

    from etl_craft.services.operations import alert_delivery
    from fixtures.metadata import task_run

    ctx, _pipeline, source, task, _channel, data = alerts
    with ctx.engine.begin() as conn:
        task_run(conn, data, source, "FAILED", rows_written=0)
        transitions.finalize_pipeline_run(conn, source, RunStatus.FAILED)
    with acting_as(SYSTEM_ACTOR):
        context = task_for(ctx, source, task)
    sent = []
    monkeypatch.setattr(
        alert_delivery,
        "post",
        lambda url, body, headers: sent.append(json.loads(body)) or (204, None),
    )
    assert alert_delivery.deliver(ctx, context).variables["ALERT_SENT"] is True
    [payload] = sent
    assert payload["statistics"]["tasks"] == {"succeeded": 0, "failed": 1, "skipped": 0}
    assert payload["statistics"]["rows"] == {"read": None, "written": 0, "rejected": None}
    assert [entry["code"] for entry in payload["tasks"]] == ["load"]
    assert payload["tasks_more"] == 0
    assert "rows read not recorded, written 0, rejected not recorded" in payload["body"]


def test_a_webhook_alert_hands_off_the_failure_without_data_sql_or_parameter_values(
    alerts, monkeypatch
):
    import json

    from etl_craft.core.enums import FailureClass
    from etl_craft.core.failures import Failure
    from etl_craft.services.operations import alert_delivery

    ctx, pipeline, source, task, _channel, data = alerts
    with ctx.engine.begin() as conn:
        conn.execute(
            text("UPDATE CFG_PIPELINES SET SLA_IN_HOURS=2 WHERE PIPELINE_ID=:p"), {"p": pipeline}
        )
        summary = transitions.find_or_create_task_run(conn, data, source).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
        transitions.claim_attempt(
            conn,
            attempt,
            SYSTEM_ACTOR,
            owner="test",
            lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
        )
        transitions.record_attempt_failure(
            conn, attempt, Failure(FailureClass.PERMANENT, "ProgrammingError", "42P01")
        )
        transitions.finish_attempt(conn, attempt, "FAILED", SYSTEM_ACTOR, owner="test")
        transitions.finish_task_run(conn, summary, status="FAILED")
        transitions.finalize_pipeline_run(conn, source, RunStatus.FAILED)
    with acting_as(SYSTEM_ACTOR):
        context = task_for(ctx, source, task)
    sent = []
    monkeypatch.setattr(
        alert_delivery,
        "post",
        lambda url, body, headers: sent.append(body) or (204, None),
    )
    assert alert_delivery.deliver(ctx, context).variables["ALERT_SENT"] is True
    [body] = sent
    payload = json.loads(body)
    assert payload["environment"]["label"] == "CUSTOM"
    assert payload["subject"].startswith("[CUSTOM] ALERT_SOURCE")
    assert payload["pipeline"] == {"id": pipeline, "code": "ALERT_SOURCE"}
    assert payload["failure"] == {
        "task": "load",
        "attempt_id": attempt,
        "attempt_number": 1,
        "status": "FAILED",
        "failure_class": "PERMANENT",
        "error_class": None,
        "code": "42P01",
    }
    assert payload["sla"]["hours"] == 2.0 and payload["sla"]["deadline"]
    assert payload["links"] == {
        "run": f"/ui/projects/default/runs/ALERT_SOURCE/{source}",
        "audit": "/ui/projects/default/pipelines/ALERT_SOURCE?tab=audit",
        "deliveries": "/ui/projects/default/pipelines/ALERT_SOURCE?tab=overview",
    }
    assert "Failed: load try 1" in payload["body"] and "42P01" in payload["body"]
    # The task's script parameter is a definition value; the handoff never carries it.
    assert b"load.py" not in body and b"SCRIPT_FILE" not in body


def test_failed_delivery_uses_fixed_backoff_and_records_terminal_failure(alerts, monkeypatch):
    from etl_craft.core.errors import HandlerError
    from etl_craft.services.operations import alert_delivery

    ctx, source, task = failed_source(alerts)
    with acting_as(SYSTEM_ACTOR):
        context = task_for(ctx, source, task)
    delays = []

    class Clock:
        def wait(self, delay):
            delays.append(delay)
            return False

    monkeypatch.setattr(alert_delivery.threading, "Event", Clock)
    monkeypatch.setattr(alert_delivery, "post", lambda *args: (503, "HTTPError"))
    with pytest.raises(HandlerError, match=r"channel ops.*delivery failed"):
        alert_delivery.deliver(ctx, context)
    assert delays == [5, 30, 120]
    with ctx.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT STATUS AS status,ATTEMPT_NUMBER AS number "
                "FROM AUD_ALERT_EVENT_DELIVERIES ORDER BY DELIVERY_ID"
            )
        ).all()
    assert [r.number for r in rows if r.status == "STARTED"] == [1, 2, 3, 4]
    assert rows[-1].status == "FAILED"


def test_missing_admin_secret_reference_refuses_channel_without_echo(alerts, monkeypatch):
    from etl_craft.core.errors import ConfigurationError
    from etl_craft.services.operations import alert_delivery

    ctx, source, task = failed_source(alerts)
    with acting_as(SYSTEM_ACTOR):
        context = task_for(ctx, source, task)
    monkeypatch.delenv("ALERT_URL")
    with pytest.raises(ConfigurationError, match="channel ops, variable ALERT_URL: missing"):
        alert_delivery.deliver(ctx, context)


def test_slack_delivery_uses_plain_text_shape(alerts, monkeypatch):
    import json

    from etl_craft.services.operations import alert_delivery

    with alerts[0].engine.begin() as conn:
        conn.execute(text("UPDATE CFG_ALERT_CHANNELS SET KIND='SLACK'"))
    ctx, source, task = failed_source(alerts)
    with acting_as(SYSTEM_ACTOR):
        context = task_for(ctx, source, task)
    sent = []
    monkeypatch.setattr(
        alert_delivery,
        "post",
        lambda url, body, headers: sent.append(json.loads(body)) or (200, None),
    )
    alert_delivery.deliver(ctx, context)
    assert sent[0]["text"].startswith("[CUSTOM] ALERT_SOURCE") and sent[0]["link_names"] is False


def test_sla_breach_is_admitted_only_where_enforce_sla_is_on(alerts):
    from etl_craft.services.operations.alert_admission import admit_pending

    ctx, _pipeline, source, _task, _channel, _data = alerts
    with ctx.engine.begin() as conn:
        transitions.mark_sla_breached(conn, source)
    relaxed = replace(
        ctx, config=replace(ctx.config, limits=replace(ctx.config.limits, enforce_sla=False))
    )
    with acting_as(SYSTEM_ACTOR):
        assert admit_pending(relaxed) == ()
        (run,) = admit_pending(ctx)
    with ctx.engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT TRIGGER FROM AUD_ALERT_EVENT_DELIVERIES WHERE PIPELINE_RUN_ID=:r"),
                {"r": run},
            ).scalar_one()
            == "SLA_BREACH"
        )


def test_a_new_or_changed_subscription_never_replays_history(alerts):
    from etl_craft.services.operations.alert_admission import admit_pending

    ctx, pipeline, source, _task, _channel, _data = alerts
    with ctx.engine.begin() as conn:
        conn.execute(text("UPDATE CFG_ALERT_CHANNELS SET ACTIVE_FLAG='N'"))
        transitions.finalize_pipeline_run(conn, source, RunStatus.FAILED)
        conn.execute(text("UPDATE CFG_ALERT_CHANNELS SET ACTIVE_FLAG='Y'"))
        later = start_run(conn, pipeline)
        transitions.finalize_pipeline_run(conn, later, RunStatus.FAILED)
    assert admit_pending(ctx) == ()
    with ctx.engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT SOURCE_RUN_ID FROM AUD_ALERT_EVENT_DELIVERIES WHERE STATUS='ADMITTED'")
            ).scalar_one()
            == later
        )


@pytest.mark.parametrize(
    ("statuses", "attempts", "event"),
    [
        (("SUCCESS", "SUCCESS"), 1, "SUCCESS"),
        (("SUCCESS", "SKIPPED"), 1, "COMPLETED_WITH_ERRORS"),
        (("SUCCESS", "SUCCESS"), 2, "COMPLETED_WITH_ERRORS"),
    ],
)
def test_a_successful_run_is_reported_as_success_or_completed_with_errors(
    alerts, statuses, attempts, event
):

    ctx, pipeline, source, task, _channel, data = alerts
    with ctx.engine.begin() as conn:
        transitions.finalize_pipeline_run(conn, source, RunStatus.SKIPPED)
        conn.execute(
            text(
                "INSERT INTO CFG_TASK_PARAMETERS(TASK_ID,PARAMETER_NAME,PARAMETER_VALUE) "
                "VALUES(:t,'ALERT_ON','SUCCESS|COMPLETED_WITH_ERRORS')"
            ),
            {"t": task},
        )
    with ctx.engine.begin() as conn:
        other = add_task(conn, pipeline, "other", "PYTHON", SCRIPT_FILE="other.py")
        source = start_run(conn, pipeline)
        for task_id, status in zip((data, other), statuses, strict=True):
            binding = transitions.find_or_create_task_run(conn, task_id, source)
            conn.execute(
                text(
                    "UPDATE AUD_TASK_RUN_LOG SET STATUS=:s,ATTEMPT_COUNT=:a,END_DATE=START_DATE "
                    "WHERE TASK_RUN_ID=:id"
                ),
                {"s": status, "a": attempts, "id": binding.task_run_id},
            )
        # The alert task's own no-op run in the source never makes it unclean.
        binding = transitions.find_or_create_task_run(conn, task, source)
        conn.execute(
            text("UPDATE AUD_TASK_RUN_LOG SET STATUS='SKIPPED' WHERE TASK_RUN_ID=:id"),
            {"id": binding.task_run_id},
        )
        transitions.finalize_pipeline_run(conn, source, RunStatus.SUCCESS)
    with ctx.engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT TRIGGER FROM AUD_ALERT_EVENT_DELIVERIES WHERE PIPELINE_RUN_ID=:r"),
                {"r": source},
            ).scalar_one()
            == event
        )


def test_concurrent_observers_admit_one_live_alert(alerts):
    from etl_craft.services.operations.alert_admission import admit_pending
    from fixtures.races import two_at_once

    ctx, _pipeline, source, _task, _channel, _data = alerts
    with ctx.engine.begin() as conn:
        transitions.mark_sla_breached(conn, source)
    first, second = two_at_once(
        lambda: admit_pending(ctx), lambda: admit_pending(ctx), at=(ctx.engine, "begin")
    )
    assert len(first + second) == 1


def test_crash_after_receiver_acceptance_replays_the_same_event_id(alerts, monkeypatch):
    import json

    from etl_craft.core.errors import InjectedFaultError
    from etl_craft.services.operations import alert_delivery

    ctx, source, task = failed_source(alerts)
    with acting_as(SYSTEM_ACTOR):
        context = task_for(ctx, source, task)
    events = []

    def interrupted(url, body, headers):
        events.append(json.loads(body)["event_id"])
        raise InjectedFaultError("crash after remote acceptance")

    monkeypatch.setattr(alert_delivery, "post", interrupted)
    with pytest.raises(InjectedFaultError):
        alert_delivery.deliver(ctx, context)

    def accepted(url, body, headers):
        events.append(json.loads(body)["event_id"])
        return 200, None

    monkeypatch.setattr(alert_delivery, "post", accepted)
    alert_delivery.deliver(ctx, context)
    assert len(events) == 2 and events[0] == events[1]


def test_alert_history_and_actor_guards_are_immutable_and_project_scoped(alerts):
    from sqlalchemy.exc import DBAPIError

    from etl_craft.core.alerts import AlertStatus, AlertTrigger
    from etl_craft.engine.alert_deliveries import AlertEvent, append
    from etl_craft.services.operations.alert_history import history

    ctx, _source, _task = failed_source(alerts)
    with acting_as(SYSTEM_ACTOR), ctx.engine.begin() as conn:
        append(
            conn,
            _source,
            AlertEvent(_source, alerts[4], "condition-event", AlertTrigger.CONDITION),
            AlertStatus.SENT,
        )
    with ctx.engine.connect() as conn:
        records = history(conn, 1, ("ALERT_SOURCE",))
        assert {record.status for record in records} == {"SENT", "ADMITTED"}
        assert len({record.delivery_id for record in records}) == 2
        assert all(record.delivery_id > 0 for record in records)
        assert history(conn, 2, ("ALERT_SOURCE",)) == ()
        assert history(conn, 1, ("OTHER",)) == ()
    for sql in (
        "UPDATE AUD_ALERT_EVENT_DELIVERIES SET EVENT_ID='changed'",
        "DELETE FROM AUD_ALERT_EVENT_DELIVERIES",
    ):
        with (
            pytest.raises(DBAPIError, match=r"append-only|written only"),
            ctx.engine.begin() as conn,
        ):
            conn.execute(text(sql))


def test_end_alert_executes_over_tls_inside_its_paused_source(
    alerts, webhook, monkeypatch, tmp_path
):
    import hashlib
    import hmac
    import json

    import yaml

    from etl_craft.config import load_config
    from etl_craft.controller.alerts import AlertTasks
    from etl_craft.engine.repository.pauses import record_pause
    from etl_craft.execution.pools.local import LocalPool
    from etl_craft.services.operations.alert_admission import admit_pending
    from fixtures.cancellation import wait_for
    from fixtures.engine_db import profile_block

    ctx, source, task = failed_source(alerts)
    root = tmp_path / "project"
    root.mkdir()
    path = root / "craft-connector.yml"
    block = profile_block(ctx.config.engine, ctx.config.engine.schema or "main")
    if ctx.config.engine.jdbc_url.startswith("jdbc:sqlite:"):
        block["Jdbc_url"] = "jdbc:sqlite:" + str(ctx.engine.url.database)
    path.write_text(
        yaml.safe_dump(
            {
                "Secrets": {"Source_type": "ENVIRONMENT"},
                "Orchestration": {"Project": "default"},
                "Engine": {"dev": block},
            },
            sort_keys=False,
        )
    )
    ctx = replace(ctx, config=load_config(path))
    address, received, _ = webhook
    monkeypatch.setenv("ALERT_URL", address + "/secret-endpoint")
    with acting_as(SYSTEM_ACTOR):
        with ctx.engine.begin() as conn:
            record_pause(conn, alerts[1], "operator", "investigate failure")
        pool = LocalPool(ctx.engine, ctx.config)
        alerts_queue = AlertTasks()
        try:
            alerts_queue.advance(ctx, pool)
            wait_for(lambda: bool(received))
        finally:
            pool.close()
        assert len(received) == 1
        path, body, headers = received[0]
        assert path == "/secret-endpoint"
        expected = hmac.new(
            ("private-signing-key-" + "x" * 32).encode(),
            headers["X-Etl-Craft-Timestamp"].encode() + b"." + body,
            hashlib.sha256,
        ).hexdigest()
        assert headers["X-Etl-Craft-Signature"] == "v1=" + expected
        assert json.loads(body)["run"]["id"] == source
        with ctx.engine.connect() as conn:
            tasks = (
                conn.execute(
                    text("SELECT TASK_ID AS task FROM AUD_TASK_RUN_LOG WHERE PIPELINE_RUN_ID=:run"),
                    {"run": source},
                )
                .scalars()
                .all()
            )
            assert tasks == [task]
            assert (
                conn.execute(
                    text("SELECT STATUS FROM AUD_PIPELINES_RUN_LOG WHERE PIPELINE_RUN_ID=:source"),
                    {"source": source},
                ).scalar_one()
                == RunStatus.FAILED
            )
        assert admit_pending(ctx) == ()


class RecordingPool:
    """A pool with a free slot that only remembers what it was given."""

    def __init__(self):
        from collections import Counter

        self.submitted = []
        self.free = Counter(warehouse=1, python=1)

    def capacity(self):
        from types import SimpleNamespace

        return SimpleNamespace(free=self.free)

    def submit(self, spec):
        self.submitted.append(spec.pipeline_run_id)
        return spec

    def status(self, handle):
        from types import SimpleNamespace

        return SimpleNamespace(state=HandleState.RUNNING, error=None)


def deliveries(conn):
    return conn.execute(
        text(
            "SELECT PIPELINE_RUN_ID AS run, TRIGGER AS trigger, STATUS AS status, "
            "ERROR_CLASS AS error_class FROM AUD_ALERT_EVENT_DELIVERIES ORDER BY DELIVERY_ID"
        )
    ).all()


def test_an_alert_of_an_aborted_run_fails_and_the_next_alert_goes_out(alerts, tmp_path, caplog):
    from etl_craft.controller.alerts import AlertTasks
    from etl_craft.engine.repository.pipelines import selected_project
    from etl_craft.services.operations.alert_admission import admit_pending
    from etl_craft.services.operations.controls import request_control
    from etl_craft.services.operations.requests import ControlRequest

    ctx, pipeline, source, _task, _channel, _data = alerts
    path = tmp_path / "craft-connector.yml"
    ctx = replace(ctx, config=replace(ctx.config, config_path=path))
    pool, queue = RecordingPool(), AlertTasks()
    with acting_as(SYSTEM_ACTOR):
        with ctx.engine.begin() as conn:
            transitions.mark_sla_breached(conn, source)
        assert admit_pending(ctx) == (source,)
        with selected_project(1):
            request_control(
                ctx,
                ControlRequest(
                    pipeline_code="ALERT_SOURCE",
                    action=ControlAction.ABORT,
                    run_id=source,
                    reason="too slow",
                ),
            )
        with ctx.engine.begin() as conn:
            later = start_run(conn, pipeline)
            transitions.finalize_pipeline_run(conn, later, RunStatus.FAILED)
        queue.advance(ctx, pool)
        queue.advance(ctx, pool)
    assert pool.submitted == [later]
    with ctx.engine.connect() as conn:
        assert [tuple(row) for row in deliveries(conn)] == [
            (source, "SLA_BREACH", "ADMITTED", None),
            (later, "FAILURE", "ADMITTED", None),
            (source, "SLA_BREACH", "FAILED", "PreflightError"),
        ]
        ended = conn.execute(
            text(
                "SELECT STATUS AS status, ERROR_MESSAGE AS error FROM AUD_TASK_RUN_LOG "
                "WHERE PIPELINE_RUN_ID=:run"
            ),
            {"run": source},
        ).one()
    assert ended.status == RunStatus.FAILED and "fenced by ABORT" in ended.error
    (said,) = [r.getMessage() for r in caplog.records if r.name == "etl_craft.controller.alerts"]
    assert said.startswith(f"ALERT_SOURCE.notify: no SLA_BREACH alert for run {source}: could not")
    assert "fenced by ABORT" in said


def test_a_queued_alert_that_may_no_longer_start_ends_with_the_reason(alerts, tmp_path):
    from etl_craft.controller.alerts import AlertTasks

    ctx, source, _task = failed_source(alerts)
    path = tmp_path / "craft-connector.yml"
    ctx = replace(ctx, config=replace(ctx.config, config_path=path))
    pool = RecordingPool()
    with acting_as(SYSTEM_ACTOR):
        AlertTasks().advance(ctx, pool)
        assert pool.submitted == [source]
        with ctx.engine.begin() as conn:
            conn.execute(text("UPDATE CFG_POOLS SET ACTIVE_FLAG='N' WHERE POOL_NAME='default'"))
        AlertTasks().advance(ctx, pool)  # The next controller finds the attempt still queued.
        AlertTasks().advance(ctx, pool)
    assert pool.submitted == [source]
    with ctx.engine.connect() as conn:
        assert [row.status for row in deliveries(conn)] == ["ADMITTED", "FAILED"]
        attempt = conn.execute(
            text("SELECT STATUS AS status, ERROR_MESSAGE AS error FROM AUD_TASK_ATTEMPTS")
        ).one()
    assert attempt.status == AttemptStatus.CANCELLED
    assert "POOL='default' is ACTIVE_FLAG=N" in attempt.error


@pytest.mark.parametrize("minutes,sent", [(1, True), (60, False)])
def test_an_alert_waits_for_a_fault_that_may_pass(
    alerts, tmp_path, monkeypatch, caplog, minutes, sent
):
    """The project's files cannot be read for a while: the alert goes out afterwards, or fails."""
    from etl_craft.controller import alerts as controller_alerts

    ctx, source, _task = failed_source(alerts)
    with ctx.engine.begin() as conn:
        later = start_run(conn, alerts[1])
        transitions.finalize_pipeline_run(conn, later, RunStatus.FAILED)
    ctx = replace(ctx, config=replace(ctx.config, config_path=tmp_path / "craft-connector.yml"))
    admit, clock, pool = controller_alerts.admit_attempt, [0.0], RecordingPool()

    def unreadable_at_first(engine, config, run):
        if run.pipeline_run_id == source and clock[0] < minutes * 60:
            raise OSError(28, "No space left on device")
        if run.pipeline_run_id == source and not sent:
            raise ConfigurationError("bundle: read failed (EndpointConnectionError)")
        return admit(engine, config, run)

    monkeypatch.setattr(controller_alerts, "admit_attempt", unreadable_at_first)
    queue = controller_alerts.AlertTasks(lambda: clock[0])
    with acting_as(SYSTEM_ACTOR):
        for clock[0] in (0.0, 1.0, *(60.0 * n for n in range(1, minutes + 1))):
            queue.advance(ctx, pool)
    assert pool.submitted == ([later, source] if sent else [later])
    with ctx.engine.connect() as conn:
        assert [tuple(row) for row in deliveries(conn)][2:] == (
            [] if sent else [(source, "FAILURE", "FAILED", "PreflightError")]
        )
    said = [r.getMessage() for r in caplog.records if r.name == "etl_craft.controller.alerts"]
    assert said[0].startswith(f"ALERT_SOURCE.notify: an alert for run {source} cannot start yet: ")
    assert "No space left on device; trying again every 60 s for 60 minutes" in said[0]
    assert len(said) == (1 if sent else 2)


def test_an_alert_that_an_agent_took_meanwhile_has_an_hour_again(alerts, tmp_path, monkeypatch):
    """The hour of the first fault is long over when the agent's try is lost."""
    from etl_craft.controller import alerts as controller_alerts

    ctx, source, _task = failed_source(alerts)
    ctx = replace(ctx, config=replace(ctx.config, config_path=tmp_path / "craft-connector.yml"))
    clock, now = [0.0], datetime.now(UTC)

    def unreadable(engine, config, run):
        raise OSError(110, "Connection timed out")

    monkeypatch.setattr(controller_alerts, "admit_attempt", unreadable)
    queue = controller_alerts.AlertTasks(lambda: clock[0])
    with acting_as(SYSTEM_ACTOR):
        queue.advance(ctx, RecordingPool())
        with ctx.engine.begin() as conn:
            task_run = conn.execute(
                text("SELECT TASK_RUN_ID AS id FROM AUD_ALERT_EVENT_DELIVERIES")
            ).scalar_one()
            attempt = transitions.queue_attempt(conn, task_run, SYSTEM_ACTOR)
            transitions.claim_attempt(
                conn, attempt, SYSTEM_ACTOR, owner="agent", lease_expires_at=now
            )
        queue.advance(ctx, RecordingPool())
        with ctx.engine.begin() as conn:
            transitions.lose_attempt(conn, attempt, SYSTEM_ACTOR, owner="agent")
        clock[0] = 2 * controller_alerts.PATIENCE_SECONDS
        queue.advance(ctx, RecordingPool())
    with ctx.engine.connect() as conn:
        assert [tuple(row) for row in deliveries(conn)] == [(source, "FAILURE", "ADMITTED", None)]


def test_alerts_that_cannot_start_take_turns_after_those_not_tried_yet(
    alerts, tmp_path, monkeypatch
):
    """Each failed start takes so long that the first alert is due again before the third's turn."""
    from etl_craft.controller import alerts as controller_alerts

    ctx, first, _task = failed_source(alerts)
    runs = [first]
    with ctx.engine.begin() as conn:
        for _ in range(3):
            runs.append(start_run(conn, alerts[1]))
            transitions.finalize_pipeline_run(conn, runs[-1], RunStatus.FAILED)
    ctx = replace(ctx, config=replace(ctx.config, config_path=tmp_path / "craft-connector.yml"))
    admit, clock, pool = controller_alerts.admit_attempt, [0.0], RecordingPool()
    *stuck, newest = runs

    def unreadable(engine, config, run):
        if run.pipeline_run_id in stuck:
            clock[0] += 60.0
            raise OSError(110, "Connection timed out")
        return admit(engine, config, run)

    monkeypatch.setattr(controller_alerts, "admit_attempt", unreadable)
    monkeypatch.setattr(controller_alerts, "READ_AHEAD", 2)
    queue = controller_alerts.AlertTasks(lambda: clock[0])
    with acting_as(SYSTEM_ACTOR):
        for _ in range(4):
            queue.advance(ctx, pool)
        assert pool.submitted == [newest]
        later = stuck.pop()
        for _ in range(2):
            queue.advance(ctx, pool)
    assert pool.submitted == [newest, later]


@pytest.mark.parametrize(
    "name,value,expected",
    [
        ("ALERT_CHANNEL", "missing", "ALERT_CHANNEL='missing' is missing"),
        ("ALERT_ON", "SLA_BREACH|LATE", "ALERT_ON='LATE': expected"),
    ],
)
def test_a_wrong_alert_task_is_reported_once_and_the_others_still_send(
    alerts, caplog, name, value, expected
):
    from etl_craft.services.operations.alert_admission import admit_pending

    ctx, pipeline, source, _task, _channel, _data = alerts
    right = {"ALERT_CHANNEL": "ops", "ALERT_ON": "SLA_BREACH"}
    parameters = right | {name: value}
    reported = {}
    with ctx.engine.begin() as conn:
        wrong = add_pipeline(conn, "WRONG")
        broken = add_task(conn, wrong, "broken", "ALERT", **parameters)
        # Its own pipeline comes first, so its error would hide the alert that follows.
        conn.execute(
            text("UPDATE CFG_TASKS SET ACTIVE_FLAG='N' WHERE TASK_CODE='notify'"),
        )
        add_task(conn, pipeline, "tell", "ALERT", ALERT_CHANNEL="ops", ALERT_ON="SLA_BREACH")
        transitions.mark_sla_breached(conn, source)
    with acting_as(SYSTEM_ACTOR):
        assert admit_pending(ctx, reported=reported) == (source,)
        assert admit_pending(ctx, reported=reported) == ()
    with ctx.engine.connect() as conn:
        ((*refused, reason),) = refused_runs(conn)
    assert refused == [wrong, broken] and expected in reason
    (said,) = [r.getMessage() for r in caplog.records if r.levelname == "ERROR"]
    assert said.startswith("WRONG.broken: no alerts: ") and expected in said

    def change(statement, **values):
        with ctx.engine.begin() as conn:
            conn.execute(text(statement), {"task": broken, **values})
        with acting_as(SYSTEM_ACTOR):
            admit_pending(ctx, reported=reported)
        with ctx.engine.connect() as conn:
            return len(refused_runs(conn))

    # It is said again when it comes back after the task was right, or was switched off.
    setting = (
        f"UPDATE CFG_TASK_PARAMETERS SET PARAMETER_VALUE=:value "
        f"WHERE TASK_ID=:task AND PARAMETER_NAME='{name}'"
    )
    switch = "UPDATE CFG_TASKS SET ACTIVE_FLAG=:flag WHERE TASK_ID=:task"
    assert change(setting, value=right[name]) == 1
    assert change(setting, value=value) == 2
    assert change(switch, flag="N") == 2
    assert change(switch, flag="Y") == 3


@pytest.mark.parametrize(
    "name,value",
    [
        ("ALERT_URL", "http://receiver.invalid/private-value"),
        ("ALERT_URL", "https://receiver.invalid:not-a-port/private-value"),
        ("ALERT_KEY", "tiny-private-value"),
        ("ALERT_KEY", "\udcff" * 32),
    ],
)
def test_bad_channel_secret_values_refuse_without_echoing_them(alerts, monkeypatch, name, value):
    from etl_craft.core.errors import ConfigurationError
    from etl_craft.services.operations import alert_delivery

    ctx, source, task = failed_source(alerts)
    monkeypatch.setenv(name, value)
    with acting_as(SYSTEM_ACTOR):
        context = task_for(ctx, source, task)
    with pytest.raises(ConfigurationError) as caught:
        alert_delivery.deliver(ctx, context)
    message = str(caught.value)
    assert "channel ops" in message and name in message and "expected" in message
    assert value not in message


def test_retention_keeps_an_unsent_delivery_and_prunes_it_after_sending(alerts, monkeypatch):
    from etl_craft.core.actor import purpose
    from etl_craft.engine.queries import statement
    from etl_craft.engine.repository.pipelines import selected_project
    from etl_craft.services.operations import alert_delivery

    ctx, source, task = failed_source(alerts)
    params = {"cutoff": datetime.now(UTC) + timedelta(days=1)}
    token = purpose.set("retention")
    try:
        with acting_as(SYSTEM_ACTOR), selected_project(ctx.project_id), ctx.engine.begin() as conn:
            assert (
                conn.execute(
                    statement(conn, "retention_aud_alert_event_deliveries"), params
                ).rowcount
                == 0
            )
        monkeypatch.setattr(alert_delivery, "post", lambda *_: (204, None))
        with acting_as(SYSTEM_ACTOR):
            assert alert_delivery.deliver(ctx, task_for(ctx, source, task)).variables["ALERT_SENT"]
        with acting_as(SYSTEM_ACTOR), selected_project(ctx.project_id), ctx.engine.begin() as conn:
            conn.execute(statement(conn, "retention_aud_alert_event_deliveries"), params)
            assert (
                conn.execute(text("SELECT COUNT(*) FROM AUD_ALERT_EVENT_DELIVERIES")).scalar_one()
                == 0
            )
    finally:
        purpose.reset(token)


def test_loading_channel_refuses_engine_credential_variable(alerts):
    from etl_craft.core.errors import ConfigurationError
    from etl_craft.services.operations import alert_delivery

    ctx, source, task = failed_source(alerts)
    engine_profile = replace(ctx.config.engine, extra={"secret_var": "ALERT_KEY"})
    ctx = replace(ctx, config=replace(ctx.config, engine=engine_profile))
    with acting_as(SYSTEM_ACTOR):
        context = task_for(ctx, source, task)
    with pytest.raises(
        ConfigurationError,
        match="channel ops, variable ALERT_KEY: reserved for host infrastructure",
    ):
        alert_delivery.deliver(ctx, context)


def condition_met(ctx, run, task):
    """Record the gate decision that admits a condition alert, as the scheduler does."""
    with ctx.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO AUD_GATE_DECISIONS (PIPELINE_RUN_ID,TASK_ID,CONDITION_TEXT,RESULT,"
                "REASON) VALUES (:run,:task,'load.FAILED','SATISFIED',"
                "'condition [load.FAILED] is met: load.FAILED=true')"
            ),
            {"run": run, "task": task},
        )


def test_a_condition_alert_sends_once_inside_its_own_run(alerts, monkeypatch):
    import json

    from etl_craft.core.enums import ActionName
    from etl_craft.services.operations import alert_delivery
    from etl_craft.services.operations.alert_admission import admit_pending
    from fixtures.actions import act

    ctx, pipeline, source, task, channel, data = alerts
    with ctx.engine.begin() as conn:
        add_dependency(conn, pipeline, task, data, "FAILURE")
    received = []
    monkeypatch.setattr(
        alert_delivery, "post", lambda url, body, headers: received.append(body) or (204, None)
    )
    with acting_as(SYSTEM_ACTOR):
        condition_met(ctx, source, task)
        context = task_for(ctx, source, task)
        assert alert_delivery.deliver(ctx, context).variables["ALERT_SENT"] is True
        assert alert_delivery.deliver(ctx, context).variables["ALERT_SENT"] is True
    assert len(received) == 1
    with acting_as(SYSTEM_ACTOR):
        shown = act(ctx, ActionName.EXPLAIN, pipeline_code="ALERT_SOURCE", task_code="notify")
    assert (shown.alert.outcome, shown.alert.condition) == ("SENT", True)
    assert "load.FAILED=true" in shown.alert.reason
    sent = json.loads(received[0])
    assert sent["run"]["id"] == source
    assert "load.FAILED=true" in json.dumps(sent)
    with ctx.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT PIPELINE_RUN_ID AS run, SOURCE_RUN_ID AS source, CHANNEL_ID AS channel, "
                "TRIGGER AS trigger, STATUS AS status FROM AUD_ALERT_EVENT_DELIVERIES"
            )
        ).all()
    assert {(r.run, r.source, r.channel, r.trigger) for r in rows} == {
        (source, source, channel, "CONDITION")
    }
    assert "ADMITTED" not in {r.status for r in rows}
    with ctx.engine.begin() as conn:
        transitions.finalize_pipeline_run(conn, source, RunStatus.FAILED)
    with acting_as(SYSTEM_ACTOR):
        assert admit_pending(ctx) == ()


def test_end_alerts_stay_out_of_whole_pipeline_runs(alerts):
    from etl_craft.engine.repository.dependencies import fetch_pipeline_graph
    from etl_craft.engine.run_scopes import TaskSelection, scheduled

    ctx, pipeline, _source, task, _channel, data = alerts
    with ctx.engine.connect() as conn:
        graph = fetch_pipeline_graph(conn, pipeline)
    assert [t.task_id for t in scheduled(graph, None).tasks] == [data]
    alert_run = scheduled(graph, TaskSelection((task,), ignore_dependencies=True))
    assert [t.task_id for t in alert_run.tasks] == [task]


def test_a_local_condition_alert_receives_its_channel_credentials(alerts):
    from etl_craft.execution.channel_credentials import task_values

    ctx, pipeline, source, task, _channel, data = alerts
    with ctx.engine.begin() as conn:
        add_dependency(conn, pipeline, task, data, "FAILURE")
        task_run = transitions.find_or_create_task_run(conn, task, source).task_run_id
    assert set(task_values(ctx.engine, ctx.config, task_run)) == {"ALERT_URL", "ALERT_KEY"}


def test_an_end_alert_shows_what_it_sent_for_each_run(alerts, monkeypatch):
    from etl_craft.core.enums import ActionName
    from etl_craft.engine.repository.runs import fetch_task_statuses_for_run
    from etl_craft.services.operations import alert_delivery
    from fixtures.actions import act

    ctx, pipeline, source, task, _channel, _data = alerts
    monkeypatch.setattr(alert_delivery, "post", lambda url, body, headers: (204, None))
    with acting_as(SYSTEM_ACTOR):
        failed_source(alerts)
        assert alert_delivery.deliver(ctx, task_for(ctx, source, task)).variables["ALERT_SENT"]
        with ctx.engine.begin() as conn:
            quiet = start_run(conn, pipeline)
            transitions.finalize_pipeline_run(conn, quiet, RunStatus.SUCCESS)
        with ctx.engine.connect() as conn:
            skipped_rows = fetch_task_statuses_for_run(conn, pipeline, quiet)
        sent = act(
            ctx, ActionName.EXPLAIN, pipeline_code="ALERT_SOURCE", task_code="notify", run_id=source
        ).alert
        skipped = act(
            ctx, ActionName.EXPLAIN, pipeline_code="ALERT_SOURCE", task_code="notify", run_id=quiet
        ).alert
    assert next(row.status for row in skipped_rows if row.task_id == task) == RunStatus.SKIPPED
    assert (sent.outcome, sent.condition) == ("SENT", False)
    assert [(d.trigger, d.status, d.alert_run_id) for d in sent.deliveries][-1] == (
        "FAILURE",
        "SENT",
        source,
    )
    assert skipped.outcome == "SKIPPED"
    assert skipped.reason.startswith("Nothing was sent: no event in ALERT_ON")
