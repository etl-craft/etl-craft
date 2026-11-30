"""Local claims take an attempt queued over 30 minutes ahead of newer higher-priority work."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from etl_craft.core.actor import SYSTEM_ACTOR
from etl_craft.engine import agent_transitions, transitions
from fixtures.metadata import add_pipeline, add_task

pytestmark = pytest.mark.usefixtures("selected_default_project")


def queued(db, code, priority, minutes):
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, code)
        conn.execute(
            text("UPDATE CFG_PIPELINES SET PRIORITY=:priority WHERE PIPELINE_ID=:id"),
            {"priority": priority, "id": pipeline},
        )
        task = add_task(conn, pipeline, "T")
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET QUEUED_AT=:at WHERE ATTEMPT_ID=:id"),
            {"at": datetime.now(UTC) - timedelta(minutes=minutes), "id": attempt},
        )
    return attempt


def claim(db, attempt, candidates):
    capacity = {
        "owner": "local",
        "host": "local-host",
        "candidate_ids": candidates,
        "lease": datetime.now(UTC) + timedelta(seconds=60),
        "local_cpu": 100,
        "local_memory_mb": 100_000,
        "local_slots": 100,
        "python_slots": 100,
        "warehouse_slots": 100,
    }
    with db.engine.begin() as conn:
        return agent_transitions.claim_with_capacity(
            conn, attempt, SYSTEM_ACTOR, capacity, wait=True
        )


@pytest.mark.parametrize(("backlog_minutes", "first"), [(31, "backlog"), (10, "urgent")])
def test_local_claims_age_a_waiting_attempt_past_newer_priority(engine_db, backlog_minutes, first):
    backlog = queued(engine_db, "BACKLOG", -5, backlog_minutes)
    urgent = queued(engine_db, "URGENT", 10, 1)
    order = {"backlog": backlog, "urgent": urgent}
    later = urgent if first == "backlog" else backlog
    candidates = (backlog, urgent)
    # Only the attempt the ordering selects may claim; the other waits for the next claim.
    assert claim(engine_db, later, candidates) is False
    assert claim(engine_db, order[first], candidates) is True
    assert claim(engine_db, later, candidates) is True


def test_explain_says_when_a_queued_attempt_aged(engine_db):
    from etl_craft.core.actor import Actor, ActorKind
    from etl_craft.core.enums import ActionName, ApiRole
    from etl_craft.services.operations import OperationContext
    from etl_craft.services.operations.actions import invoke
    from etl_craft.services.operations.requests import TaskSelection

    queued(engine_db, "BACKLOG", 0, 45)
    queued(engine_db, "FRESH", 0, 5)
    ctx = OperationContext(
        engine_db.engine, engine_db.config, Actor("owner", ActorKind.USER), role=ApiRole.ADMIN,
        project="default",
    )  # fmt: skip

    def explained(code):
        return invoke(ctx, ActionName.EXPLAIN, TaskSelection(pipeline_code=code, task_code="T"))

    aged = explained("BACKLOG")
    assert aged.state == "queued" and aged.aged_at is not None
    assert "claims take it ahead of newer work" in aged.next_action
    fresh = explained("FRESH")
    assert fresh.aged_at is None and "ahead of newer work" not in fresh.next_action
