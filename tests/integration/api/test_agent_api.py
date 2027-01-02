"""Agent credentials and exact owned attempts are the only entrance to the agent protocol."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from etl_craft import __version__
from etl_craft.api.app import create_app
from etl_craft.config import ConnectionProfile
from etl_craft.core.actor import SYSTEM_ACTOR
from etl_craft.core.agent_resources import AttemptSample
from etl_craft.core.enums import (
    ActionName,
    ApiRole,
    AttemptStatus,
    DeploymentTopology,
)
from etl_craft.core.ownership import attempt_holder
from etl_craft.core.text import sha256_hex
from etl_craft.engine import transitions
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.services.operations import OperationContext
from etl_craft.services.operations.actions import invoke
from etl_craft.services.operations.deploy import DeployInput
from etl_craft.services.operations.serialization import encode
from etl_craft.services.operations.tokens import TokenCreate
from fixtures.agents import resources
from fixtures.metadata import add_pipeline, add_source_column, add_task

pytestmark = pytest.mark.parametrize(
    "empty_engine_db",
    [pytest.param("postgresql", marks=pytest.mark.engine_postgres)],
    indirect=True,
)


@pytest.fixture
def agent_scene(engine_db, tmp_path, monkeypatch):
    monkeypatch.setenv("ETL_CRAFT_TEST_PRIVACY_SECRET", "test-only-project-privacy")
    warehouse = ConnectionProfile(
        "WAREHOUSE", "test", f"jdbc:duckdb:{tmp_path / 'w.duckdb'}", "", "NONE", schema="main"
    )
    config = replace(
        engine_db.config,
        config_path=tmp_path / "craft-connector.yml",
        deployment=DeploymentTopology.CONTROLLER_AGENTS,
        privacy_hmac_secret="ETL_CRAFT_TEST_PRIVACY_SECRET",
        warehouse=warehouse,
        log_dir=tmp_path / "logs",
    )
    ctx = OperationContext(engine_db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    agent = invoke(
        ctx,
        ActionName.TOKEN_CREATE,
        TokenCreate(name="agent-a", role=ApiRole.AGENT, pool="default"),
    )
    human = invoke(ctx, ActionName.TOKEN_CREATE, TokenCreate(name="person", role=ApiRole.ADMIN))
    with TestClient(create_app(ctx)) as client:
        headers = {"Authorization": f"Bearer {agent.token}"}
        registered = client.post(
            "/api/v1/agent/register",
            headers=headers,
            json={"version": __version__, "pool": "default", "resources": encode(resources())},
        )
        assert registered.status_code == 200, registered.text
        yield (
            engine_db,
            client,
            headers,
            {"Authorization": f"Bearer {human.token}"},
            agent.metadata.token_id,
            config,
        )


def queue(db, handler="SQL", **params):
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        task = add_task(conn, pipeline, "T", handler, **params)
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        return transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)


def claim(scene, handler="SQL", **params):
    db, client, headers, _, _, _ = scene
    attempt = queue(db, handler, **params)
    answer = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={
            "version": __version__,
            "free_kinds": ["PYTHON" if handler == "PYTHON" else "WAREHOUSE"],
        },
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["data"]["task"]["attempt_id"] == attempt
    return attempt


def test_controller_metrics_follow_agent_slots_children_and_stale_heartbeats(agent_scene):
    from etl_craft.engine.metrics import install
    from etl_craft.services.operations.metrics import scrape
    from fixtures.metrics import value

    db, _, _, _, owner, config = agent_scene
    install(db.engine).leader = True
    attempt = claim(agent_scene)
    assert (
        post(agent_scene, "report", attempt_id=attempt, operation="START", pid=123).status_code
        == 200
    )
    ctx = OperationContext(db.engine, config, SYSTEM_ACTOR)
    now = datetime.now(UTC)
    body = scrape(ctx, now=now).body
    assert value(body, "active_agents", pool="default") == 1
    assert value(body, "agent_running_children", pool="default", agent=str(owner)) == 1
    assert (
        value(
            body,
            "agent_slots",
            pool="default",
            agent=str(owner),
            slot_kind="WAREHOUSE",
            status="used",
        )
        == 1
    )
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE SYS_AGENTS SET HEARTBEAT_AT=:now WHERE AGENT_ID=:id"),
            {"now": now - timedelta(seconds=40), "id": owner},
        )
    body = scrape(ctx, now=now).body
    assert value(body, "active_agents", pool="default") == 0
    assert value(body, "agent_heartbeat_age_seconds", pool="default", agent=str(owner)) == 40
    assert (
        value(
            body,
            "agent_slots",
            pool="default",
            agent=str(owner),
            slot_kind="WAREHOUSE",
            status="free",
        )
        == 0
    )


def test_agent_and_account_credentials_cannot_cross_protocols(agent_scene):
    _, client, agent, person, _, _ = agent_scene
    response = client.get("/api/v1/projects/default/pipelines", headers=agent)
    assert response.status_code == 403
    response = client.post(
        "/api/v1/agent/deregister", headers=person, json={"version": __version__}
    )
    assert response.status_code == 403


def test_every_agent_request_refuses_a_different_package_version(agent_scene):
    _, client, headers, _, _, _ = agent_scene
    response = client.post(
        "/api/v1/agent/deregister", headers=headers, json={"version": "wrong-version"}
    )
    assert response.status_code == 409
    assert "wrong-version" in response.text and __version__ in response.text


def test_a_queued_attempt_is_claimed_by_its_token_identity(agent_scene):
    from fixtures.round_trips import count_round_trips

    db, _, _, _, owner, _ = agent_scene
    attempt = queue(db)
    with count_round_trips(db.engine) as counter:
        reply = claim_available(agent_scene)
    assert reply.data["task"]["attempt_id"] == attempt
    assert counter.counts["engine_statements"] == 17, counter.queries
    assert counter.counts["engine_transactions"] == 2
    assert counter.counts["engine_connections"] == 0
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT LEASE_OWNER_ID AS owner_id, STATUS AS status, RESERVED_CPU AS cpu, "
                "RESERVED_MEMORY_MB AS memory FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).one()
    assert row.owner_id == str(owner)
    assert row.status == "CLAIMED"
    assert row.cpu == 0.25 and row.memory == 128


def test_lost_claim_response_replays_one_attempt_and_rejects_changed_request(agent_scene):
    from etl_craft.core.errors import ExitCode

    db, _, _, _, _, _ = agent_scene
    attempt = queue(db)
    credential = "A" * 43
    request = {
        "free_kinds": ["WAREHOUSE"],
        "request_key": "claim-once",
        "proposed_credential": credential,
    }
    first = post(agent_scene, "claim", **request)
    replay = post(agent_scene, "claim", **request)
    for reply in (first, replay):
        assert reply.status_code == 200, reply.text
        assert reply.json()["data"]["task"]["attempt_id"] == attempt
        assert reply.json()["data"]["credential"] == credential
    refused = post(agent_scene, "claim", **(request | {"free_kinds": ["PYTHON"]}))
    assert refused.json()["exit_code"] == ExitCode.AGENT_RECEIPT_CONFLICT
    assert "claim-once" in refused.text
    assert "digest" in refused.text
    with db.engine.connect() as conn:
        receipt = conn.execute(
            text(
                "SELECT ATTEMPT_ID AS attempt_id, CREDENTIAL_SHA256 AS digest, RESULT AS result "
                "FROM SYS_AGENT_REQUEST_RECEIPTS WHERE REQUEST_KEY='claim-once'"
            )
        ).one()
        assert receipt.attempt_id == attempt
        assert receipt.digest == sha256_hex(credential.encode())
        assert credential not in receipt.result
        assert (
            conn.execute(
                text("SELECT COUNT(*) AS tokens FROM CFG_API_TOKENS WHERE ATTEMPT_ID=:id"),
                {"id": attempt},
            ).scalar_one()
            == 1
        )


def test_log_chunks_are_ordered_shared_and_idempotent(agent_scene):
    db, client, headers, _, _, _ = agent_scene
    attempt = claim(agent_scene)
    chunk = {"version": __version__, "attempt_id": attempt, "sequence": 0, "content": "hello\n"}
    for _ in range(2):
        response = client.post("/api/v1/agent/log", headers=headers, json=chunk)
        assert response.status_code == 200, response.text
    with db.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT CONTENT AS content, BYTE_LENGTH AS byte_length "
                "FROM SYS_ATTEMPT_LOG_CHUNKS WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).all()
    assert len(rows) == 1 and rows[0].content == "hello\n" and rows[0].byte_length == 6
    for changed in ({"content": "other"}, {"sequence": 2}):
        response = client.post("/api/v1/agent/log", headers=headers, json=chunk | changed)
        assert response.status_code == 400
        assert str(attempt) in response.text and "sequence" in response.text


def test_an_expired_owner_cannot_append_a_chunk(agent_scene):
    db, client, headers, _, _, _ = agent_scene
    attempt = claim(agent_scene)
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past WHERE ATTEMPT_ID=:id"),
            {"id": attempt, "past": datetime.now(UTC) - timedelta(seconds=1)},
        )
    response = client.post(
        "/api/v1/agent/log",
        headers=headers,
        json={"version": __version__, "attempt_id": attempt, "sequence": 0, "content": "late"},
    )
    assert response.status_code == 409
    with db.engine.connect() as conn:
        assert (
            conn.execute(text("SELECT COUNT(*) AS count FROM SYS_ATTEMPT_LOG_CHUNKS")).scalar_one()
            == 0
        )


def post(scene, route, **fields):
    _, client, headers, _, _, _ = scene
    return client.post(
        "/api/v1/agent/" + route,
        headers=headers,
        json={"version": __version__, **fields},
    )


def test_agent_and_local_sql_loads_number_rows_from_the_same_task_run(agent_scene):
    from etl_craft.agent.task_store import RemoteTaskStore
    from etl_craft.core.enums import AgentReport
    from etl_craft.core.time import as_utc
    from etl_craft.handlers import sql
    from etl_craft.handlers.registry import TaskContext
    from etl_craft.services.operations.agent_models import AgentReply
    from etl_craft.services.operations.serialization import from_json
    from etl_craft.warehouse.connection import build_warehouse_engine

    db, client, headers, _, _, config = agent_scene
    params = {"SQL_ACTION": "APPEND_TABLE", "SELECT_QUERY": "SELECT 1 AS id UNION ALL SELECT 2"}
    attempt = queue(db, TARGET_OBJECT="main.remote_rows", **params)
    claimed = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["WAREHOUSE"]},
    )
    assert claimed.status_code == 200, claimed.text
    lease = claimed.json()["data"]
    credential = {"Authorization": "Bearer " + lease["credential"]}

    class Client:
        def call(self, action, request, timeout=None):
            response = client.post("/api/v1/agent/report", headers=credential, json=encode(request))
            assert response.status_code == 200, response.text
            return AgentReply(response.json()["data"])

    store = RemoteTaskStore(Client(), attempt, lambda _: None, lease["holder_id"])
    started = store.call(replace(store.request(AgentReport.START), pid=123))
    remote = from_json(TaskContext, lease["task"] | {"config": encode(config)})
    remote = replace(remote, started_at=as_utc(started["started_at"]))
    local = replace(
        remote,
        attempt_id=None,
        owner=None,
        task_params=remote.task_params | {"TARGET_OBJECT": "main.local_rows"},
    )

    warehouse = build_warehouse_engine(config)
    try:
        with warehouse.begin() as conn:
            for target in ("remote_rows", "local_rows"):
                conn.execute(
                    text(
                        f"CREATE TABLE main.{target} (id BIGINT, EC_ROW_ID BIGINT, "
                        "EC_PIPELINE_RUN_ID BIGINT, "
                        "EC_CREATED_AT TIMESTAMP, EC_TASK_RUN_ID BIGINT, EC_PIPELINE_ID BIGINT)"
                    )
                )
                conn.execute(text(f"INSERT INTO main.{target} (id, EC_ROW_ID) VALUES (0, 30)"))
        floor = remote.task_run_id * 2**32
        for expected in ([floor + 1, floor + 2], [floor + 1, floor + 2]):
            assert sql.run(remote, store).insert_count == 2
            assert sql.run(local, db.engine).insert_count == 2
            with warehouse.begin() as conn:
                for target in ("remote_rows", "local_rows"):
                    result = conn.execute(
                        text(
                            f"SELECT EC_ROW_ID FROM main.{target} WHERE id <> 0 ORDER BY EC_ROW_ID"
                        )
                    )
                    assert list(result.scalars()) == expected
                    conn.execute(text(f"DELETE FROM main.{target}"))
    finally:
        warehouse.dispose()


def test_an_identical_ending_commits_once_even_when_delivered_concurrently(agent_scene):
    from fixtures.races import two_at_once

    db, _, _, _, _, _ = agent_scene
    attempt = claim(agent_scene)
    response = post(agent_scene, "report", attempt_id=attempt, operation="START", pid=123)
    assert response.status_code == 200, response.text
    ending = {"attempt_id": attempt, "operation": "END", "status": "SUCCESS", "exit_code": 0}
    responses = two_at_once(
        lambda: post(agent_scene, "report", **ending),
        lambda: post(agent_scene, "report", **ending),
        at="etl_craft.services.operations.agent_endings.end_report",
    )
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    response = post(agent_scene, "report", **(ending | {"status": "FAILED"}))
    assert response.status_code == 409
    with db.engine.connect() as conn:
        row = conn.execute(
            text("SELECT STATUS AS status FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
            {"id": attempt},
        ).one()
        receipts = conn.execute(
            text(
                "SELECT COUNT(*) AS n FROM AUD_ACTIONS "
                "WHERE COMMAND='agent report' AND OUTCOME='SUCCESS'"
            )
        ).scalar_one()
    assert row.status == "SUCCESS"
    assert receipts == 1


def test_duplicate_upload_after_an_api_copy_restarts_is_still_idempotent(agent_scene):

    db, _, headers, _, _, _ = agent_scene
    attempt = claim(agent_scene)
    chunk = {"attempt_id": attempt, "sequence": 0, "content": "shared text\n"}
    assert post(agent_scene, "log", **chunk).status_code == 200
    ctx = OperationContext(
        db.engine,
        replace(db.config, deployment=DeploymentTopology.CONTROLLER_AGENTS),
        SYSTEM_ACTOR,
        role=ApiRole.ADMIN,
    )
    with TestClient(create_app(ctx)) as other:
        reply = other.post(
            "/api/v1/agent/log", headers=headers, json={"version": __version__, **chunk}
        )
        assert reply.status_code == 200, reply.text
    with db.engine.connect() as conn:
        rows = conn.execute(text("SELECT CONTENT AS content FROM SYS_ATTEMPT_LOG_CHUNKS")).all()
    assert [r.content for r in rows] == ["shared text\n"]


def test_expired_lease_cannot_be_renewed_or_report_success(agent_scene):
    attempt = claim(agent_scene)
    db, _, _, _, _, _ = agent_scene
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past WHERE ATTEMPT_ID=:id"),
            {"past": datetime.now(UTC) - timedelta(seconds=1), "id": attempt},
        )
    response = post(agent_scene, "renew", attempts=[attempt], resources=encode(resources()))
    assert response.status_code == 200, response.text
    assert response.json()["data"]["renewed"] == []
    response = post(agent_scene, "report", attempt_id=attempt, operation="END", status="SUCCESS")
    assert response.status_code == 409


def test_expired_agent_cannot_refresh_capacity_without_registering_again(agent_scene):
    db, _, _, _, agent_id, _ = agent_scene
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE SYS_AGENTS SET HEARTBEAT_AT=:past WHERE AGENT_ID=:id"),
            {"past": datetime.now(UTC) - timedelta(seconds=31), "id": agent_id},
        )
    response = post(agent_scene, "renew", attempts=[], resources=encode(resources()))
    assert response.status_code == 409, response.text
    assert "expired" in response.text


def second_agent(scene, *, measured=None, pool="default"):
    from etl_craft.services.operations.identity import authenticated_context
    from etl_craft.services.operations.tokens import authenticate

    db, client, _, _, _, _ = scene
    ctx = OperationContext(
        db.engine,
        replace(db.config, deployment=DeploymentTopology.CONTROLLER_AGENTS),
        SYSTEM_ACTOR,
        role=ApiRole.ADMIN,
    )
    token = invoke(
        ctx,
        ActionName.TOKEN_CREATE,
        TokenCreate(name="agent-b", role=ApiRole.AGENT, pool=pool),
    )
    headers = {"Authorization": f"Bearer {token.token}"}
    answer = client.post(
        "/api/v1/agent/register",
        headers=headers,
        json={
            "version": __version__,
            "pool": pool,
            "resources": encode(measured or resources()),
        },
    )
    assert answer.status_code == 200, answer.text
    return authenticated_context(ctx, authenticate(ctx, token.token)), headers


def test_commands_are_durable_acknowledged_and_refused_for_gone_agents(agent_scene):
    _, client, _, human, agent_id, _ = agent_scene
    for operation in ("DRAIN", "RESUME", "STOP"):
        response = client.post(
            "/api/v1/agents/commands",
            headers=human,
            json={"agent_id": agent_id, "command": operation},
        )
        assert response.status_code == 200, response.text
        command_id = response.json()["data"]["command_id"]
        reply = post(agent_scene, "renew", attempts=[], resources=encode(resources()))
        commands = reply.json()["data"]["commands"]
        assert any(c["command_id"] == command_id and c["command"] == operation for c in commands)
        reply = post(
            agent_scene,
            "renew",
            attempts=[],
            resources=encode(resources()),
            acknowledged_commands=[command_id],
        )
        assert reply.status_code == 200, reply.text
        assert not reply.json()["data"]["commands"]
    assert post(agent_scene, "deregister").status_code == 200
    response = client.post(
        "/api/v1/agents/commands", headers=human, json={"agent_id": agent_id, "command": "RESUME"}
    )
    assert response.status_code == 409 and str(agent_id) in response.text


def test_two_agents_racing_on_an_overlapping_scope_reserve_it_only_once(agent_scene):
    from etl_craft.services.operations import agent_claims
    from etl_craft.services.operations.agent_models import AgentClaim
    from etl_craft.services.operations.identity import authenticated_context
    from etl_craft.services.operations.tokens import authenticate
    from fixtures.races import two_at_once

    db, client, first_headers, _, _, _ = agent_scene
    measured = resources(cpus=0.3)
    reply = post(agent_scene, "renew", attempts=[], resources=encode(measured))
    assert reply.status_code == 200, reply.text
    second, _ = second_agent(agent_scene, measured=measured)
    raw = first_headers["Authorization"].removeprefix("Bearer ")
    first = authenticated_context(second, authenticate(second, raw))
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "RACE")
        tasks = [add_task(conn, pipeline, code) for code in ("A", "B")]
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        attempts = []
        for task in tasks:
            summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
            attempts.append(transitions.queue_attempt(conn, summary, SYSTEM_ACTOR))
    request = AgentClaim(version=__version__, free_kinds=("WAREHOUSE",))
    results = two_at_once(
        lambda: agent_claims.claim_once(first, request, first.credential_token_id),
        lambda: agent_claims.claim_once(second, request, second.credential_token_id),
        at="etl_craft.services.operations.agent_claims.claim_once",
    )
    assert sum(r is not None for r in results) == 1
    with db.engine.connect() as conn:
        claimed = (
            conn.execute(
                text(
                    "SELECT ATTEMPT_ID AS attempt_id FROM AUD_TASK_ATTEMPTS WHERE STATUS='CLAIMED'"
                )
            )
            .scalars()
            .all()
        )
    assert len(claimed) == 1 and claimed[0] in attempts
    answer = client.get("/api/v1/agents", headers=agent_scene[3])
    assert answer.status_code == 200, answer.text
    assert all(a["free"]["WAREHOUSE"] == 0 for a in answer.json()["agents"])


def test_a_stale_lock_passes_to_an_agent_only_after_it_confirms_the_holder(agent_scene):
    from etl_craft.config.targets import active_catalog
    from etl_craft.engine import locks, resource_locks

    db, client, headers, _, _, config = agent_scene
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "LOCKED")
        task = add_task(conn, pipeline, "write", TARGET_OBJECT="s.fenced")
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
    claimed = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["WAREHOUSE"]},
    )
    assert claimed.json()["data"]["task"]["attempt_id"] == attempt
    key = locks.target("s.fenced", active_catalog(config)).key
    old = resource_locks.Holder("action:old", "old", SYSTEM_ACTOR)
    with db.engine.begin() as conn:
        assert resource_locks.acquire(conn, key, "target", old).budget is not None
        conn.execute(
            text("UPDATE SYS_RESOURCE_LOCKS SET LEASE_EXPIRES_AT=:past"),
            {"past": datetime.now(UTC) - timedelta(seconds=1)},
        )
    lock = {
        "version": __version__,
        "attempt_id": attempt,
        "operation": "LOCK",
        "lock_key": key,
        "lock_wait_seconds": 5,
    }
    first = client.post("/api/v1/agent/report", headers=headers, json=lock)
    assert first.status_code == 200, first.text
    assert first.json()["data"]["acquired"] is False
    assert first.json()["data"]["stale_holder"] == "action:old"
    second = client.post(
        "/api/v1/agent/report", headers=headers, json=lock | {"confirmed_holder": "action:old"}
    )
    assert second.status_code == 200, second.text
    assert second.json()["data"]["acquired"] is True
    with db.engine.connect() as conn:
        holder = conn.execute(text("SELECT HOLDER_ID AS holder_id FROM SYS_RESOURCE_LOCKS"))
        assert holder.scalar_one() == attempt_holder(
            attempt, sha256_hex(headers["Authorization"].removeprefix("Bearer ").encode())
        )


@pytest.mark.parametrize("change", ["revoked", "expired", "account-disabled"])
def test_a_waiting_claim_rechecks_its_credential_before_admitting_work(agent_scene, change):
    from etl_craft.engine import resource_locks
    from etl_craft.services.operations import agent_claims
    from fixtures.races import paused_after

    db, client, headers, _, agent_id, _ = agent_scene

    def waiting_claim():
        return client.post(
            "/api/v1/agent/claim",
            headers=headers,
            json={"version": __version__, "free_kinds": ["WAREHOUSE"]},
        )

    def no_work_yet(*args, **kwargs):
        return True

    with paused_after(waiting_claim, owner=agent_claims, name="claim_once", when=no_work_yet):
        with db.engine.begin() as conn:
            if change == "account-disabled":
                conn.execute(
                    text(
                        "UPDATE CFG_ACCOUNTS SET ACTIVE_FLAG='N' WHERE ACCOUNT_ID="
                        "(SELECT ACCOUNT_ID FROM CFG_API_TOKENS WHERE TOKEN_ID=:id)"
                    ),
                    {"id": agent_id},
                )
            else:
                column = "REVOKED_AT" if change == "revoked" else "EXPIRES_AT"
                conn.execute(
                    text(f"UPDATE CFG_API_TOKENS SET {column}=:past WHERE TOKEN_ID=:id"),
                    {"past": datetime.now(UTC) - timedelta(seconds=1), "id": agent_id},
                )
        queued = queue(db)
        with db.engine.begin() as conn:
            resource_locks.notify(conn)
    with db.engine.connect() as conn:
        status = conn.execute(
            text("SELECT STATUS AS status FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
            {"id": queued},
        ).scalar_one()
    assert status == "QUEUED"


def test_claim_clears_the_previous_queued_reason(agent_scene):
    db, client, headers, _, _, _ = agent_scene
    attempt = queue(db)
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET ERROR_MESSAGE=:reason WHERE ATTEMPT_ID=:id"),
            {"reason": "QUEUED: no eligible agent", "id": attempt},
        )
    answer = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["WAREHOUSE"]},
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["data"]["task"]["attempt_id"] == attempt
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STATUS AS status, ERROR_MESSAGE AS error_message "
                "FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).one()
    assert row.status == "CLAIMED"
    assert row.error_message is None


@pytest.mark.parametrize("confirmed", [False, True])
def test_cancellation_needs_warehouse_confirmation_from_the_pinned_owner(agent_scene, confirmed):
    from etl_craft.core.enums import AttemptStatus, ControlAction, ControlStatus
    from etl_craft.services.operations.requests import ControlRequest

    db, client, headers, _, _, config = agent_scene
    attempt = claim(agent_scene)
    started = post(
        agent_scene,
        "report",
        attempt_id=attempt,
        operation="START",
        pid=123,
        process_start="cancelled-child-birth",
    )
    assert started.status_code == 200, started.text
    ctx = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    pending = invoke(
        ctx,
        ActionName.CONTROL,
        ControlRequest(pipeline_code="P", action=ControlAction.ABORT, reason="cancel owned work"),
    )
    response = client.post(
        "/api/v1/agent/report",
        headers=headers,
        json={
            "version": __version__,
            "attempt_id": attempt,
            "operation": "CANCEL",
            "pid": 123,
            "process_start": "cancelled-child-birth",
            "queries_ended": confirmed,
            "error_message": "warehouse confirmation still pending",
        },
    )
    assert response.status_code == 200, response.text
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STATUS AS status, CANCEL_REQUESTED_AT AS requested, "
                "CANCEL_ACKNOWLEDGED_AT AS acknowledged FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).one()
        from etl_craft.engine.controls import get

        view = get(conn, pending.control_id)
    assert row.status == AttemptStatus.RUNNING
    assert row.requested is not None
    assert (row.acknowledged is not None) == confirmed
    assert view.status == ControlStatus.ACKNOWLEDGED
    assert (view.attempts[0].queries_ended_at is not None) == confirmed
    if not confirmed:
        assert "warehouse confirmation still pending" in view.message
    if confirmed:
        ended = client.post(
            "/api/v1/agent/report",
            headers=headers,
            json={
                "version": __version__,
                "attempt_id": attempt,
                "operation": "END",
                "status": "CANCELLED",
                "queries_ended": True,
            },
        )
        assert ended.status_code == 200, ended.text
        from etl_craft.execution.control_flow import advance

        advance(db.engine, pending.pipeline_run_id, observed=True)
        with db.engine.connect() as conn:
            assert get(conn, pending.control_id).status == ControlStatus.COMPLETED


@pytest.mark.parametrize("invalid", ["expired", "unrequested"])
def test_cancellation_acknowledgement_requires_a_live_pinned_attempt(agent_scene, invalid):
    from etl_craft.core.enums import ControlAction
    from etl_craft.services.operations.requests import ControlRequest

    db, client, headers, _, _, config = agent_scene
    attempt = claim(agent_scene)
    if invalid == "expired":
        ctx = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
        invoke(
            ctx,
            ActionName.CONTROL,
            ControlRequest(
                pipeline_code="P", action=ControlAction.ABORT, reason="cancel owned work"
            ),
        )
        with db.engine.begin() as conn:
            conn.execute(
                text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past WHERE ATTEMPT_ID=:id"),
                {"past": datetime.now(UTC) - timedelta(seconds=1), "id": attempt},
            )
    response = client.post(
        "/api/v1/agent/report",
        headers=headers,
        json={
            "version": __version__,
            "attempt_id": attempt,
            "operation": "CANCEL",
            "queries_ended": True,
        },
    )
    assert response.status_code == (409 if invalid == "expired" else 403), response.text
    with db.engine.connect() as conn:
        acknowledged = conn.execute(
            text(
                "SELECT CANCEL_ACKNOWLEDGED_AT AS acknowledged FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).scalar_one()
        observations = conn.execute(
            text(
                "SELECT COUNT(*) AS observations FROM AUD_ATTEMPT_END_CHECKS WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).scalar_one()
    assert acknowledged is None and observations == 0


def queue_pipeline_work(db, code, *, count=1, priority=0, limit=8, **parameters):
    """Queue independent tasks with explicit order and admission metadata."""
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, code)
        conn.execute(
            text(
                "UPDATE CFG_PIPELINES SET PRIORITY=:priority, MAX_PARALLEL_TASKS=:limit "
                "WHERE PIPELINE_ID=:id"
            ),
            {"priority": priority, "limit": limit, "id": pipeline},
        )
        tasks = [add_task(conn, pipeline, f"T{index}", **parameters) for index in range(count)]
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        attempts = []
        for task in tasks:
            summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
            attempts.append(transitions.queue_attempt(conn, summary, SYSTEM_ACTOR))
    return attempts


def claim_available(scene, *, config=None):
    """Exercise the nonblocking claim service used by every long poll."""
    from etl_craft.core.enums import SlotKind
    from etl_craft.services.operations.agent_claims import claim_once
    from etl_craft.services.operations.agent_models import AgentClaim

    db, _, _, _, owner, current = scene
    ctx = OperationContext(
        db.engine, config or current, SYSTEM_ACTOR, role=ApiRole.AGENT, credential_token_id=owner
    )
    return claim_once(ctx, AgentClaim(version=__version__, free_kinds=(SlotKind.WAREHOUSE,)), owner)


def test_queue_priority_and_oldest_tie_break(agent_scene):
    db = agent_scene[0]
    low = queue_pipeline_work(db, "LOW", priority=-1)[0]
    first = queue_pipeline_work(db, "FIRST", priority=5)[0]
    second = queue_pipeline_work(db, "SECOND", priority=5)[0]
    now = datetime.now(UTC)
    # All three queued within the last half hour: none has aged, so priority decides.
    with db.engine.begin() as conn:
        for identity, queued_at in (
            (low, now - timedelta(minutes=20)),
            (first, now - timedelta(minutes=5)),
            (second, now - timedelta(minutes=10)),
        ):
            conn.execute(
                text("UPDATE AUD_TASK_ATTEMPTS SET QUEUED_AT=:queued WHERE ATTEMPT_ID=:id"),
                {"id": identity, "queued": queued_at},
            )
    assert claim_available(agent_scene).data["task"]["attempt_id"] == second
    assert claim_available(agent_scene).data["task"]["attempt_id"] == first
    with db.engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT STATUS AS status FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
                {"id": low},
            )
            .one()
            .status
            == "QUEUED"
        )


def age(db, attempt, minutes):
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET QUEUED_AT=:queued WHERE ATTEMPT_ID=:id"),
            {"id": attempt, "queued": datetime.now(UTC) - timedelta(minutes=minutes)},
        )


def test_an_aged_attempt_is_claimed_ahead_of_newer_higher_priority_work(agent_scene):
    db = agent_scene[0]
    waiting = queue_pipeline_work(db, "BACKLOG", priority=-5)[0]
    urgent = queue_pipeline_work(db, "URGENT", count=3, priority=10)
    age(db, waiting, 31)
    for minutes, attempt in zip((3, 2, 1), urgent, strict=True):
        age(db, attempt, minutes)
    # A stream of higher-priority work no longer holds the 31-minute-old attempt back.
    assert claim_available(agent_scene).data["task"]["attempt_id"] == waiting
    assert claim_available(agent_scene).data["task"]["attempt_id"] == urgent[0]


def test_aging_never_admits_work_past_its_pipeline_limit(agent_scene):
    db = agent_scene[0]
    running, aged = queue_pipeline_work(db, "LIMITED", count=2, limit=1)
    assert claim_available(agent_scene).data["task"]["attempt_id"] == running
    fresh = queue_pipeline_work(db, "FRESH", priority=10)[0]
    age(db, aged, 45)
    assert claim_available(agent_scene).data["task"]["attempt_id"] == fresh
    assert claim_available(agent_scene) is None
    with db.engine.connect() as conn:
        status = conn.execute(
            text("SELECT STATUS AS status FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
            {"id": aged},
        ).scalar_one()
    assert status == "QUEUED"


def test_pipeline_limit_skips_blocked_work_and_preserves_its_reason(agent_scene):
    db = agent_scene[0]
    first, blocked = queue_pipeline_work(db, "LIMITED", count=2, priority=10, limit=1)
    other = queue_pipeline_work(db, "OTHER")[0]
    assert claim_available(agent_scene).data["task"]["attempt_id"] == first
    assert claim_available(agent_scene).data["task"]["attempt_id"] == other
    assert claim_available(agent_scene) is None
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STATUS AS status, ERROR_MESSAGE AS reason "
                "FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": blocked},
        ).one()
    assert row.status == "QUEUED"
    assert "pipeline LIMITED" in row.reason
    assert "MAX_PARALLEL_TASKS=1" in row.reason


def test_warehouse_limit_is_shared_between_pipelines(agent_scene):
    db = agent_scene[0]
    queue_pipeline_work(db, "ONE")
    second = queue_pipeline_work(db, "TWO")[0]
    config = replace(agent_scene[-1], max_warehouse_queries=1)
    assert claim_available(agent_scene, config=config) is not None
    assert claim_available(agent_scene, config=config) is None
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STATUS AS status, ERROR_MESSAGE AS reason "
                "FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": second},
        ).one()
    assert row.status == "QUEUED"
    assert "warehouse at MAX_WAREHOUSE_QUERIES=1" in row.reason


def test_resource_request_does_not_sum_the_cluster(agent_scene):
    db = agent_scene[0]
    queued = queue_pipeline_work(db, "TOO_BIG", MEMORY_REQUEST_MB="40960")[0]
    assert claim_available(agent_scene) is None
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STATUS AS status, RESERVED_CPU AS cpu, "
                "RESERVED_MEMORY_MB AS memory FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": queued},
        ).one()
    assert row.status == "QUEUED"
    assert row.cpu == row.memory == 0


@pytest.mark.parametrize("status", ["SUCCESS", "FAILED", "CANCELLED", "TIMED_OUT"])
def test_claimed_resources_are_released_with_the_ending(agent_scene, status):
    from etl_craft.core.enums import AttemptStatus

    db, _, _, _, owner, _ = agent_scene
    queued = queue_pipeline_work(db, "RELEASE", CPU_REQUEST="1", MEMORY_REQUEST_MB="256")[0]
    assert claim_available(agent_scene) is not None
    with db.engine.begin() as conn:
        before = conn.execute(
            text(
                "SELECT RESERVED_CPU AS cpu, RESERVED_MEMORY_MB AS memory "
                "FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": queued},
        ).one()
        assert before.cpu == 1
        assert before.memory == 256
        transitions.finish_attempt(
            conn, queued, AttemptStatus(status), SYSTEM_ACTOR, owner=str(owner)
        )
        after = conn.execute(
            text(
                "SELECT RESERVED_CPU AS cpu, RESERVED_MEMORY_MB AS memory "
                "FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": queued},
        ).one()
        assert after.cpu == after.memory == 0


@pytest.mark.parametrize("bound", ["pipeline", "warehouse"])
def test_pipeline_limit_holds_with_a_thousand_ready_attempts(agent_scene, bound):
    db = agent_scene[0]
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "BURST")
        conn.execute(
            text("UPDATE CFG_PIPELINES SET MAX_PARALLEL_TASKS=:limit WHERE PIPELINE_ID=:id"),
            {"id": pipeline, "limit": 1 if bound == "pipeline" else 1000},
        )
        conn.execute(
            text(
                "INSERT INTO CFG_TASKS (PIPELINE_ID,TASK_CODE,TASK_TYPE) "
                "SELECT :id, 'T'||CAST(n AS varchar), 'SQL' "
                "FROM generate_series(1,1000) AS n"
            ),
            {"id": pipeline},
        )
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        conn.execute(
            text(
                "INSERT INTO AUD_TASK_RUNS (PIPELINE_RUN_ID,TASK_ID,STATUS) "
                "SELECT :run,TASK_ID,'IN_PROGRESS' FROM CFG_TASKS WHERE PIPELINE_ID=:id"
            ),
            {"run": run, "id": pipeline},
        )
        conn.execute(
            text(
                "INSERT INTO AUD_TASK_ATTEMPTS "
                "(TASK_RUN_ID,ATTEMPT_NUMBER,STATUS,QUEUED_AT) "
                "SELECT TASK_RUN_ID,1,'QUEUED',clock_timestamp() "
                "FROM AUD_TASK_RUNS WHERE PIPELINE_RUN_ID=:run"
            ),
            {"run": run},
        )
    config = replace(agent_scene[-1], max_warehouse_queries=1 if bound == "warehouse" else None)
    assert claim_available(agent_scene, config=config) is not None
    assert claim_available(agent_scene, config=config) is None
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT COUNT(*) FILTER (WHERE STATUS='CLAIMED') AS claimed, "
                "COUNT(*) FILTER (WHERE STATUS='QUEUED') AS queued "
                "FROM AUD_TASK_ATTEMPTS"
            )
        ).one()
    assert row.claimed == 1
    assert row.queued == 999


def test_resource_reason_names_the_request_and_largest_individual_agent(agent_scene):
    db = agent_scene[0]
    queued = queue_pipeline_work(db, "RESOURCE_REASON", MEMORY_REQUEST_MB="40960")[0]
    assert claim_available(agent_scene) is None
    with db.engine.connect() as conn:
        row = conn.execute(
            text("SELECT ERROR_MESSAGE AS reason FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
            {"id": queued},
        ).one()
    for part in ("needs 40960 MB", "largest agent in pool default", "MB free of", "Add capacity"):
        assert part in row.reason

    _, client, _, human, _, _ = agent_scene
    status = client.get(
        "/api/v1/projects/default/status",
        headers=human,
        params={"pipeline_code": "RESOURCE_REASON"},
    )
    assert status.status_code == 200, status.text
    assert status.json()["tasks"][0]["error"] == row.reason
    explanation = client.get(
        "/api/v1/projects/default/explanations",
        headers=human,
        params={"pipeline_code": "RESOURCE_REASON", "task_code": "T0"},
    )
    assert explanation.status_code == 200, explanation.text
    assert explanation.json()["state"] == "queued"
    assert explanation.json()["next_action"] == row.reason


def test_large_python_work_is_claimed_only_by_the_agent_that_fits(agent_scene):
    from etl_craft.core.enums import SlotKind
    from etl_craft.core.resources import GIB
    from etl_craft.services.operations.agent_claims import claim_once
    from etl_craft.services.operations.agent_models import AgentClaim

    db, client, _, _, _, config = agent_scene
    ctx = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    large = invoke(
        ctx,
        ActionName.TOKEN_CREATE,
        TokenCreate(name="large-agent", role=ApiRole.AGENT, pool="default"),
    )
    headers = {"Authorization": f"Bearer {large.token}"}
    large_resources = resources(cpus=8, memory=8 * GIB, node="large-host", host="large")
    large_resources = replace(
        large_resources,
        allocation=replace(large_resources.allocation, host_cpus=8, host_memory=8 * GIB),
    )
    registered = client.post(
        "/api/v1/agent/register",
        headers=headers,
        json={
            "version": __version__,
            "pool": "default",
            "resources": encode(large_resources),
        },
    )
    assert registered.status_code == 200, registered.text
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "LARGE")
        task = add_task(
            conn, pipeline, "load", handler="PYTHON", CPU_REQUEST="2", MEMORY_REQUEST_MB="3072"
        )
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
    request = AgentClaim(version=__version__, free_kinds=(SlotKind.PYTHON,))
    for owner, fits in ((agent_scene[4], False), (large.metadata.token_id, True)):
        agent_ctx = replace(ctx, role=ApiRole.AGENT, credential_token_id=owner)
        reply = claim_once(agent_ctx, request, owner)
        if fits:
            assert reply.data["task"]["attempt_id"] == attempt
        else:
            assert reply is None


@pytest.mark.parametrize("pool", ["missing", "disabled"])
def test_agent_registration_requires_an_active_pool(agent_scene, pool):
    db, client, _, _, _, config = agent_scene
    if pool == "disabled":
        with db.engine.begin() as conn:
            conn.execute(
                text("INSERT INTO CFG_POOLS (POOL_NAME,ACTIVE_FLAG) VALUES ('disabled','N')")
            )
    ctx = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    token = invoke(
        ctx,
        ActionName.TOKEN_CREATE,
        TokenCreate(name="new-agent", role=ApiRole.AGENT, pool="default"),
    )
    answer = client.post(
        "/api/v1/agent/register",
        headers={"Authorization": f"Bearer {token.token}"},
        json={"version": __version__, "pool": pool, "resources": encode(resources())},
    )
    assert answer.status_code == 404, answer.text
    for part in (pool, "CFG_POOLS", "pool add", "--reason"):
        assert part in answer.text


@pytest.mark.parametrize("bound", ["pipeline", "warehouse"])
def test_agents_on_different_hosts_claim_under_one_deployment_limit(agent_scene, bound):
    from etl_craft.core.enums import SlotKind
    from etl_craft.services.operations.agent_claims import claim_once
    from etl_craft.services.operations.agent_models import AgentClaim
    from fixtures.races import two_at_once

    db, _, _, _, owner, config = agent_scene
    second, _ = second_agent(agent_scene, measured=resources(node="other-node", host="other-host"))
    if bound == "warehouse":
        config = replace(config, max_warehouse_queries=1)
    first = OperationContext(
        db.engine, config, SYSTEM_ACTOR, role=ApiRole.AGENT, credential_token_id=owner
    )
    second = replace(second, config=config)
    queue_pipeline_work(db, "BOUNDED", count=2, limit=1 if bound == "pipeline" else 8)
    request = AgentClaim(version=__version__, free_kinds=(SlotKind.WAREHOUSE,))
    results = two_at_once(
        lambda: claim_once(first, request, owner),
        lambda: claim_once(second, request, second.credential_token_id),
        at="etl_craft.services.operations.agent_claims.claim_once",
    )
    assert sum(reply is not None for reply in results) == 1
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT COUNT(*) AS claimed, SUM(RESERVED_CPU) AS cpu, "
                "SUM(RESERVED_MEMORY_MB) AS memory "
                "FROM AUD_TASK_ATTEMPTS WHERE STATUS='CLAIMED'"
            )
        ).one()
    assert row.claimed == 1 and row.cpu == 0.25 and row.memory == 128


def test_draining_agent_withdraws_free_resources(agent_scene):
    db, client, _, human, agent_id, _ = agent_scene
    response = client.post(
        "/api/v1/agents/commands", headers=human, json={"agent_id": agent_id, "command": "DRAIN"}
    )
    assert response.status_code == 200, response.text
    command_id = response.json()["data"]["command_id"]
    response = post(
        agent_scene,
        "renew",
        attempts=[],
        status="DRAINING",
        resources=encode(resources()),
        acknowledged_commands=[command_id],
    )
    assert response.status_code == 200, response.text
    queued = queue_pipeline_work(db, "WAIT_FOR_AGENT")[0]
    assert claim_available(agent_scene) is None
    answer = client.get("/api/v1/agents", headers=human)
    assert answer.status_code == 200, answer.text
    agent = next(a for a in answer.json()["agents"] if a["agent_id"] == agent_id)
    assert agent["free_cpu"] == agent["free_memory_mb"] == 0
    from io import StringIO

    from etl_craft.cli.output import Output
    from etl_craft.services.operations.agents import AgentsView
    from etl_craft.services.operations.serialization import from_json

    text_output = StringIO()
    Output(stdout=text_output).agents(from_json(AgentsView, answer.json()))
    assert "MEMORY_RESERVED_MB" in text_output.getvalue()
    assert "POOL\tAGENTS\tCPU" in text_output.getvalue()
    with db.engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT STATUS AS status FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
                {"id": queued},
            ).scalar_one()
            == "QUEUED"
        )


def test_missing_default_pool_cannot_bypass_custom_pool_admission(agent_scene):
    from etl_craft.core.enums import SlotKind
    from etl_craft.services.operations.agent_claims import claim_once
    from etl_craft.services.operations.agent_models import AgentClaim

    db = agent_scene[0]
    with db.engine.begin() as conn:
        conn.execute(text("INSERT INTO CFG_POOLS (POOL_NAME) VALUES ('heavy')"))
    ctx, _ = second_agent(agent_scene, pool="heavy")
    attempt = queue_pipeline_work(db, "CUSTOM_POOL", POOL="heavy")[0]
    with db.engine.begin() as conn:
        conn.execute(text("UPDATE CFG_PROJECTS SET DEFAULT_POOL='heavy'"))
        conn.execute(text("UPDATE CFG_API_TOKENS SET POOL='heavy' WHERE POOL='default'"))
        conn.execute(text("DELETE FROM CFG_POOLS WHERE POOL_NAME='default'"))
    assert (
        claim_once(
            ctx,
            AgentClaim(version=__version__, free_kinds=(SlotKind.WAREHOUSE,)),
            ctx.credential_token_id,
        )
        is None
    )
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STATUS AS status, ERROR_MESSAGE AS reason "
                "FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).one()
    assert row.status == "QUEUED"
    for part in ("CFG_POOLS.default", "missing", "expected", "restore", "pool add"):
        assert part in row.reason


def test_slot_ceiling_reason_names_free_and_advertised_slots(agent_scene):
    from etl_craft.core.resources import Ceilings, size_agent

    measured = resources()
    ceilings = Ceilings(2, 2, 0)
    measured = replace(
        measured, ceilings=ceilings, sizing=size_agent(measured.allocation, ceilings)
    )
    response = post(agent_scene, "renew", attempts=[], resources=encode(measured))
    assert response.status_code == 200, response.text
    db = agent_scene[0]
    attempt = queue_pipeline_work(db, "NO_WAREHOUSE_SLOTS")[0]
    assert claim_available(agent_scene) is None
    with db.engine.connect() as conn:
        reason = conn.execute(
            text("SELECT ERROR_MESSAGE AS reason FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
            {"id": attempt},
        ).scalar_one()
    assert "WAREHOUSE slots 0 free of 0" in reason
    assert "adjust task requests or agent slots" in reason


def test_agent_item_reports_are_fenced_and_shared_between_api_copies(agent_scene):
    from uuid import uuid4

    db, client, headers, _, _owner, config = agent_scene
    attempt = claim(agent_scene, handler="PYTHON")
    prepared = {
        "version": __version__,
        "attempt_id": attempt,
        "operation": "ITEM_PREPARE",
        "item_keys": ["page-1", "page-2"],
    }
    assert client.post("/api/v1/agent/report", headers=headers, json=prepared).status_code == 200
    assert client.post("/api/v1/agent/report", headers=headers, json=prepared).status_code == 200
    report = {
        "version": __version__,
        "attempt_id": attempt,
        "operation": "ITEM_EVENT",
        "item": {"key": "page-1", "number": 1, "status": "RUNNING", "report_id": str(uuid4())},
    }
    first = client.post("/api/v1/agent/report", headers=headers, json=report)
    assert first.status_code == 200, first.text
    assert client.post("/api/v1/agent/report", headers=headers, json=report).status_code == 200
    ctx = OperationContext(db.engine, config, SYSTEM_ACTOR)
    with TestClient(create_app(ctx)) as other:
        read = other.post(
            "/api/v1/agent/report",
            headers=headers,
            json={"version": __version__, "attempt_id": attempt, "operation": "ITEMS"},
        )
        assert read.status_code == 200, read.text
        assert read.json()["data"]["records"][0]["key"] == "page-1"
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:expired WHERE ATTEMPT_ID=:id"),
            {"expired": datetime.now(UTC) - timedelta(seconds=1), "id": attempt},
        )
    report["item"] |= {"status": "SUCCESS", "report_id": str(uuid4())}
    assert client.post("/api/v1/agent/report", headers=headers, json=report).status_code != 200
    prepared["item_keys"] = ["expired-owner-key"]
    assert client.post("/api/v1/agent/report", headers=headers, json=prepared).status_code != 200
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) AS n FROM AUD_TASK_ITEMS")).scalar_one() == 3


def test_bundle_download_is_assigned_fenced_and_hides_store_credentials(
    agent_scene, tmp_path, monkeypatch
):
    import base64

    from etl_craft.config.object_models import Artifacts
    from etl_craft.services.operations import bundles

    db, client, agent, person, _, config = agent_scene
    ctx = OperationContext(
        db.engine,
        replace(config, artifacts=Artifacts((tmp_path / "store").as_uri())),
        SYSTEM_ACTOR,
        role=ApiRole.ADMIN,
    )
    content = (
        b"Secrets:\n  Source_type: ENVIRONMENT\nEngine:\n"
        b"  dev:\n    Jdbc_url: jdbc:sqlite:engine.db\n    Schema: main\n"
    )
    scripts = {f"sql_scripts/s{n}.sql": f"SELECT {n}\n".encode() for n in range(3)}
    bundle = invoke(
        ctx,
        ActionName.DEPLOY,
        DeployInput(
            files={
                path: base64.b64encode(data).decode()
                for path, data in {"craft-connector.yml": content, **scripts}.items()
            }
        ),
    )
    attempt = claim(agent_scene)
    payload = {"version": __version__, "attempt_id": attempt, "operation": "BUNDLE"}
    manifest = client.post("/api/v1/agent/report", headers=agent, json=payload)
    assert manifest.status_code == 200, manifest.text
    data = manifest.json()["data"]
    assert data["bundle_id"] == bundle.bundle_id
    assert set(data["files"]) == {"craft-connector.yml", *scripts}
    assert str(tmp_path / "store") not in manifest.text

    def files(paths):
        answer = client.post(
            "/api/v1/agent/report", headers=agent, json=payload | {"bundle_paths": paths}
        )
        assert answer.status_code == 200, answer.text
        return {k: base64.b64decode(v) for k, v in answer.json()["data"]["content"].items()}

    # One request carries every file that fits in the batch, in the order asked.
    assert files(["craft-connector.yml", *scripts]) == {"craft-connector.yml": content, **scripts}
    # A full batch stops after the file that fills it; the first path always comes back.
    monkeypatch.setattr(bundles, "BATCH_BYTES", 1)
    assert list(files([*scripts])) == ["sql_scripts/s0.sql"]
    assert client.post("/api/v1/agent/report", headers=person, json=payload).status_code == 403
    assert (
        client.post(
            "/api/v1/agent/report", headers=agent, json=payload | {"bundle_paths": ["../outside"]}
        ).status_code
        == 404
    )
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past WHERE ATTEMPT_ID=:id"),
            {"past": datetime.now(UTC) - timedelta(seconds=1), "id": attempt},
        )
        arguments = (
            conn.execute(
                text("SELECT ARGUMENTS AS arguments FROM AUD_ACTIONS WHERE COMMAND='deploy'")
            )
            .scalars()
            .all()
        )
    assert all(base64.b64encode(content).decode() not in value for value in arguments)
    assert client.post("/api/v1/agent/report", headers=agent, json=payload).status_code == 409


def test_agent_doctor_checks_static_imports_without_executing_project_code(agent_scene, tmp_path):
    import base64

    from etl_craft.config.object_models import Artifacts

    db, client, agent, person, _, config = agent_scene
    ctx = OperationContext(
        db.engine,
        replace(config, artifacts=Artifacts((tmp_path / "store").as_uri())),
        SYSTEM_ACTOR,
        role=ApiRole.ADMIN,
    )
    files = {
        "craft-connector.yml": (
            b"Secrets:\n  Source_type: ENVIRONMENT\nEngine:\n"
            b"  dev:\n    Jdbc_url: jdbc:sqlite:engine.db\n    Schema: main\n"
        ),
        "python_scripts/check.py": (
            b"import absent_bundle_dependency_xyz\nraise AssertionError('never execute')\n"
        ),
    }
    bundle = invoke(
        ctx,
        ActionName.DEPLOY,
        DeployInput(files={name: base64.b64encode(data).decode() for name, data in files.items()}),
    )
    payload = {"version": __version__}
    discovery = client.post("/api/v1/projects/default/agent/doctor", headers=agent, json=payload)
    assert discovery.status_code == 200, discovery.text
    assert discovery.json()["imports"] == ["absent_bundle_dependency_xyz"]
    assert discovery.json()["environment"] == {"type": "CUSTOM", "name": None}
    observations = payload | {
        "bundle_id": bundle.bundle_id,
        "missing": ["absent_bundle_dependency_xyz"],
    }
    answer = client.post("/api/v1/projects/default/agent/doctor", headers=agent, json=observations)
    assert answer.status_code == 200, answer.text
    assert answer.json()["missing"] == ["absent_bundle_dependency_xyz"]
    assert (
        client.post(
            "/api/v1/projects/default/agent/doctor", headers=person, json=payload
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/v1/projects/default/agent/doctor",
            headers=agent,
            json=payload | {"bundle_id": bundle.bundle_id, "missing": ["not_in_the_bundle"]},
        ).status_code
        == 400
    )


@pytest.mark.parametrize("upload", ["bundle", "log"])
def test_streamed_upload_limits_apply_before_parsing_or_action_dispatch(
    agent_scene, monkeypatch, upload
):
    from etl_craft.services.operations.agent_models import AgentLog

    db, client, agent, person, _, _ = agent_scene
    model, path, headers = (
        (DeployInput, "/api/v1/projects/default/deploy", person)
        if upload == "bundle"
        else (AgentLog, "/api/v1/agent/log", agent)
    )
    monkeypatch.setattr(model, "MAX_BODY_BYTES", 64)
    response = client.post(path, headers=headers, content=(b" " * 40 for _ in range(3)))
    assert response.status_code == 413, response.text
    assert "request body" in response.text and "at most 64" in response.text
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) AS n FROM AUD_PROJECT_BUNDLES")).scalar_one() == 0


@pytest.mark.parametrize("budget", [0, 11, 8192])
def test_agent_ending_keeps_reported_values_and_only_the_configured_output_tail(
    agent_scene, budget
):
    from etl_craft.config.object_models import Logs
    from etl_craft.core.enums import AgentReport, AttemptStatus
    from etl_craft.core.text import byte_tail
    from etl_craft.services.operations.agent_models import AgentTask

    db, _, _, _, owner, config = agent_scene
    attempt = claim(agent_scene)
    content = "é" * 9000 + "tail output\n"
    assert (
        post(agent_scene, "log", attempt_id=attempt, sequence=0, content=content).status_code == 200
    )
    ctx = OperationContext(
        db.engine,
        replace(config, logs=Logs(tail_bytes=budget)),
        SYSTEM_ACTOR,
        credential_token_id=owner,
    )
    # The public HTTP path uses its host's default 8192-byte budget.
    reported = "ROWS = 7"
    if budget == 8192:
        reported += "\n" + "task output " * 6000
        response = post(
            agent_scene,
            "report",
            attempt_id=attempt,
            operation="END",
            status="SUCCESS",
            task_log=reported,
        )
        assert response.status_code == 200, response.text
    else:
        from etl_craft.services.operations.agent_reports import report

        report(
            ctx,
            AgentTask(
                version=__version__,
                attempt_id=attempt,
                operation=AgentReport.END,
                status=AttemptStatus.SUCCESS,
                task_log=reported,
            ),
        )
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT a.LOG_SUMMARY AS attempt_log, t.LOG_SUMMARY AS summary_log, a.LOG_PATH AS "
                "log_path FROM AUD_TASK_ATTEMPTS a JOIN AUD_TASK_RUNS t ON "
                "t.TASK_RUN_ID=a.TASK_RUN_ID WHERE a.ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).one()
    expected = "\n\n".join(p for p in (reported, byte_tail(content, budget)) if p)
    assert row.attempt_log == row.summary_log == expected
    assert row.log_path is not None
    assert len(byte_tail(content, budget).encode()) <= budget


def test_failed_external_publication_is_audited_without_changing_the_committed_agent_outcome(
    agent_scene, tmp_path
):
    db, client, _, person, _, _ = agent_scene
    attempt = claim(agent_scene)
    assert (
        post(agent_scene, "log", attempt_id=attempt, sequence=0, content="complete\n").status_code
        == 200
    )
    root = tmp_path / "logs" / "agents"
    root.parent.mkdir(exist_ok=True)
    root.write_text("unavailable store")
    ending = {"attempt_id": attempt, "operation": "END", "status": "SUCCESS"}
    # The agent has nothing to repair: the controller publishes the log again by itself.
    response = post(agent_scene, "report", **ending)
    assert response.status_code == 200, response.text
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STATUS AS status, LOG_PATH AS log_path FROM AUD_TASK_ATTEMPTS WHERE "
                "ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).one()
        [failure] = conn.execute(
            text(
                "SELECT ARGUMENTS AS arguments FROM AUD_ACTIONS WHERE COMMAND='agent log' AND "
                "OUTCOME='FAILURE'"
            )
        ).scalars()
    assert row.status == "SUCCESS" and row.log_path is None
    for part in (str(root), "upload failed", "expected a writable", "restore permissions"):
        assert part in str(failure)
    url = f"/api/v1/projects/default/attempts/{attempt}/log"
    assert client.get(url, headers=person).content == b"complete\n"
    root.unlink()
    assert post(agent_scene, "report", **ending).status_code == 200
    assert client.get(url + "?offset=3", headers=person).content == b"plete\n"


def test_agent_credential_cannot_read_a_human_log_endpoint_or_supply_a_path(agent_scene):
    db, client, agent, person, _, _ = agent_scene
    attempt = claim(agent_scene)
    response = client.get(f"/api/v1/projects/default/attempts/{attempt}/log", headers=agent)
    assert response.status_code == 403
    assert "role=AGENT" in response.text
    refused = post(
        agent_scene, "log", attempt_id=attempt, sequence=0, content="bytes", log_path="../../secret"
    )
    assert refused.status_code == 400
    with db.engine.connect() as conn:
        assert (
            conn.execute(text("SELECT COUNT(*) AS n FROM SYS_ATTEMPT_LOG_CHUNKS")).scalar_one() == 0
        )
        assert (
            conn.execute(
                text(
                    "SELECT COUNT(*) AS n FROM AUD_ACTIONS "
                    "WHERE COMMAND='logs' AND OUTCOME='REFUSED'"
                )
            ).scalar_one()
            == 1
        )

    assert (
        post(
            agent_scene, "log", attempt_id=attempt, sequence=0, content="stored private log"
        ).status_code
        == 200
    )
    assert (
        post(
            agent_scene, "report", attempt_id=attempt, operation="END", status="SUCCESS"
        ).status_code
        == 200
    )
    with db.engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT LOG_PATH AS log_path FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
                {"id": attempt},
            ).scalar_one()
            is not None
        )
    url = f"/api/v1/projects/default/attempts/{attempt}/log"
    assert client.get(url, headers=person).content == b"stored private log"
    assert client.get(url, headers=agent).status_code == 403


def test_agent_control_handoff_publishes_an_empty_log_after_the_child_settles(agent_scene):
    from etl_craft.core.actor import Actor, ActorKind
    from etl_craft.core.enums import RunStatus
    from etl_craft.execution.trigger_waits import check_trigger_waits
    from etl_craft.services.operations.log_storage import publish_pending
    from fixtures.auth import service_token

    db, client, _, person, _, config = agent_scene
    service_token(db.engine, "trigger-owner")
    actor = Actor("trigger-owner", ActorKind.SERVICE)
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "PARENT")
        add_pipeline(conn, "CHILD")
        task = add_task(conn, pipeline, "trigger", "RUN_PIPELINE", TRIGGER_PIPELINE_CODE="CHILD")
        run = transitions.create_run(conn, pipeline, actor)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, actor)
    assert claim_available(agent_scene).data["task"]["attempt_id"] == attempt
    response = post(agent_scene, "report", attempt_id=attempt, operation="START", pid=123)
    assert response.status_code == 200, response.text
    assert response.json()["data"]["trigger"]
    with db.engine.begin() as conn:
        child = conn.execute(
            text(
                "SELECT PIPELINE_RUN_ID AS run_id FROM AUD_PIPELINE_RUNS "
                "WHERE TRIGGERED_BY_TASK_RUN_ID=:summary"
            ),
            {"summary": summary},
        ).scalar_one()
        transitions.admit_run(conn, child, actor)
        transitions.finalize_pipeline_run(conn, child, RunStatus.SUCCESS)
    check_trigger_waits(db.engine, run, datetime.now(UTC))
    publish_pending(OperationContext(db.engine, config, SYSTEM_ACTOR))
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STATUS AS status, LOG_PATH AS log_path "
                "FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).one()
    assert row.status == "HANDED_OFF" and row.log_path is not None
    response = client.get(f"/api/v1/projects/default/attempts/{attempt}/log", headers=person)
    assert response.status_code == 200 and response.content == b""


def test_rule_publication_requires_its_own_live_rule_lock(agent_scene):
    from etl_craft.engine import locks
    from fixtures.metadata import add_table, insert

    db, client, headers, _, _, _ = agent_scene
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "RULE_LOCK")
        task = add_task(conn, pipeline, "T", "BUSINESS_RULES")
        other = add_task(conn, pipeline, "other_rules", "BUSINESS_RULES")
        rules = []
        for owner in (task, other):
            rules.append(
                insert(
                    conn,
                    "INSERT INTO CFG_BUSINESS_RULES (RULE_NAME,PIPELINE_ID,TASK_ID,"
                    "RULE_SQL,RULE_TYPE,RULE_KEY_COLUMN,TARGET_TABLE_ID,"
                    "WAVE_NUMBER) VALUES "
                    "('check',:pipeline,:task,:rule_sql,'REPORT','id',:target,1)",
                    "BUSINESS_RULE_ID",
                    pipeline=pipeline,
                    task=owner,
                    rule_sql="SELECT id FROM $$rows_in_scope",
                    target=add_table(conn, "main.orders"),
                )
            )
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
    claim_reply = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["WAREHOUSE"]},
    )
    assert claim_reply.json()["data"]["task"]["attempt_id"] == attempt
    own, foreign = rules
    refused = post(agent_scene, "report", attempt_id=attempt, operation="RULE_BEGIN", rule_id=own)
    assert refused.status_code == 409, refused.text
    assert "no live rule lock" in refused.text
    refused = post(
        agent_scene,
        "report",
        attempt_id=attempt,
        operation="LOCK",
        lock_key=locks.business_rule(foreign, "check").key,
        lock_wait_seconds=0.01,
    )
    assert refused.status_code == 403, refused.text
    assert "outside its resources" in refused.text
    key = locks.business_rule(own, "check").key
    acquired = post(agent_scene, "report", attempt_id=attempt, operation="LOCK", lock_key=key)
    assert acquired.status_code == 200, acquired.text
    binding = post(agent_scene, "report", attempt_id=attempt, operation="RULE_BEGIN", rule_id=own)
    assert binding.status_code == 200, binding.text
    ending = {
        "rule_id": own,
        "rule_run_id": binding.json()["data"]["business_rule_run_id"],
        "status": "SUCCESS",
        "failing_keys": ["11"],
    }
    assert (
        post(
            agent_scene, "report", attempt_id=attempt, operation="UNLOCK", lock_key=key
        ).status_code
        == 200
    )
    refused = post(
        agent_scene, "report", attempt_id=attempt, operation="RULE_END", rule_ending=ending
    )
    assert refused.status_code == 409 and "no live rule lock" in refused.text
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM AUD_BUSINESS_RULE_FLAGS")).scalar_one() == 0
    assert (
        post(agent_scene, "report", attempt_id=attempt, operation="LOCK", lock_key=key).status_code
        == 200
    )
    result = post(
        agent_scene, "report", attempt_id=attempt, operation="RULE_END", rule_ending=ending
    )
    assert result.status_code == 200, result.text
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT BUSINESS_RULE_ID AS rule, FLAGGED_KEY AS key, ACTIVE_FLAG AS active "
                "FROM AUD_BUSINESS_RULE_FLAGS"
            )
        ).one()
    assert row.rule == own and row.key == "11" and row.active == "Y"


@pytest.mark.parametrize(("rule_type", "status"), [("REJECT", 200), ("REPORT", 403)])
def test_a_rules_task_may_lock_only_the_tables_it_copies_rejects_for(
    agent_scene, rule_type, status
):
    from etl_craft.config.targets import active_catalog
    from etl_craft.engine import locks
    from fixtures.metadata import add_table, insert

    db, client, headers, _, _, config = agent_scene
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "REJECTS")
        task = add_task(conn, pipeline, "T", "BUSINESS_RULES")
        insert(
            conn,
            "INSERT INTO CFG_BUSINESS_RULES (RULE_NAME,PIPELINE_ID,TASK_ID,"
            "RULE_SQL,RULE_TYPE,RULE_KEY_COLUMN,TARGET_TABLE_ID,"
            "WAVE_NUMBER) VALUES "
            "('check',:pipeline,:task,'SELECT id FROM $$rows_in_scope',:type,'id',:target,1)",
            "BUSINESS_RULE_ID",
            pipeline=pipeline,
            task=task,
            type=rule_type,
            target=add_table(conn, "main.orders"),
        )
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
    claim = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["WAREHOUSE"]},
    )
    assert claim.json()["data"]["task"]["attempt_id"] == attempt
    catalog = active_catalog(config)
    for table, expected in (("main.orders", status), ("main.customers", 403)):
        answer = post(
            agent_scene,
            "report",
            attempt_id=attempt,
            operation="LOCK",
            lock_key=locks.target(table, catalog).key,
            lock_wait_seconds=0.01,
        )
        assert answer.status_code == expected, answer.text


def test_an_agent_is_told_from_which_run_its_task_reads(agent_scene):
    from fixtures.metadata import upstream_run

    db, client, headers, _, _, _ = agent_scene
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        task = add_task(conn, pipeline, "T", "SQL", PIPELINE_RUN_ID_FILTER="SINCE_LAST_SUCCESS")
        complete, _ = upstream_run(conn, pipeline, {task: ("SUCCESS",)})
        upstream_run(conn, pipeline, {task: ("FAILED",)}, "FAILED")
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
    claimed = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["WAREHOUSE"]},
    )
    assert claimed.json()["data"]["task"]["attempt_id"] == attempt
    state = post(agent_scene, "report", attempt_id=attempt, operation="STATE")
    assert state.status_code == 200, state.text
    assert state.json()["data"]["since_run_id"] == complete


@pytest.mark.parametrize("route", ["register", "claim", "renew"])
def test_running_agent_refuses_api_upgrade_before_mutating_ownership(
    agent_scene, monkeypatch, route
):
    from etl_craft.services.operations import agents

    db, client, headers, _, _, _ = agent_scene
    attempt = queue(db)
    monkeypatch.setattr(agents, "__version__", "99.0.0")
    fields = {
        "register": {"pool": "default", "resources": encode(resources())},
        "claim": {"free_kinds": ["WAREHOUSE"]},
        "renew": {"attempts": [], "resources": encode(resources())},
    }[route]
    response = client.post(
        f"/api/v1/agent/{route}",
        headers=headers,
        json={"version": __version__, **fields},
    )
    assert response.status_code == 409
    for part in (
        f"agent version={__version__}",
        "local version=99.0.0",
        ">=99.0.0,<100.0.0",
        "upgrade",
        "restart",
    ):
        assert part in response.text
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STATUS AS status,LEASE_OWNER_ID AS owner FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).one()
        assert row.status == "QUEUED" and row.owner is None


def test_registered_agent_stops_claiming_when_the_api_major_version_changes(
    agent_scene, monkeypatch
):
    import threading

    from etl_craft.agent.client import AgentClient
    from etl_craft.agent.loop import AgentLoop, AgentOptions
    from etl_craft.config.sizing import ceilings
    from etl_craft.core.errors import ConfigurationError
    from etl_craft.services.operations import agents
    from etl_craft.services.operations.agent_models import AgentReply

    _, client, headers, _, owner, config = agent_scene
    calls = []

    def exchange(self, action, request, **kwargs):
        calls.append(action)
        if action == ActionName.AGENT_REGISTER:
            monkeypatch.setattr(agents, "__version__", "99.0.0")
            return AgentReply({"agent_id": owner, "lease_seconds": 60})
        route = "renew" if action == ActionName.AGENT_RENEW else "claim"
        response = client.post(f"/api/v1/agent/{route}", headers=headers, json=encode(request))
        from etl_craft.core.api_errors import response_error

        raise response_error(response.status_code, response.content, route)

    monkeypatch.setenv("ETL_CRAFT_TOKEN", "test-agent")
    monkeypatch.setattr(AgentClient, "call", exchange)
    stop = threading.Event()
    with pytest.raises(
        ConfigurationError,
        match=r"local version=99\.0\.0.*>=99\.0\.0,<100\.0\.0.*upgrade agent.*restart",
    ):
        AgentLoop(
            config, AgentOptions("http://127.0.0.1:1", "default", ceilings(config)), stop
        ).serve()
    assert stop.is_set()
    assert calls.count(ActionName.AGENT_CLAIM) <= 1


def test_project_revocation_refuses_agent_dispatch(agent_scene):
    from etl_craft.core.actor import Actor, ActorKind, acting_as
    from etl_craft.core.enums import SlotKind
    from etl_craft.services.operations.agent_claims import claim_once
    from etl_craft.services.operations.agent_models import AgentClaim
    from fixtures.actions import act

    db, _, _, _, _, config = agent_scene
    admin = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    token = act(admin, ActionName.TOKEN_CREATE, name="initiator", role=ApiRole.OPERATOR)
    with acting_as(SYSTEM_ACTOR), db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "REVOKED")
        task = add_task(conn, pipeline, "T", "PYTHON")
        identity = Actor(token.metadata.name, ActorKind.SERVICE)
        run = transitions.create_run(conn, pipeline, identity)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, identity)
        agent_id = conn.execute(text("SELECT AGENT_ID AS agent_id FROM SYS_AGENTS")).scalar_one()
    for role in (ApiRole.VIEWER, ApiRole.OPERATOR):
        act(admin, ActionName.ACCESS_REVOKE, project="default", audience=role, reason="Withdraw")
    agent_ctx = replace(admin, actor=Actor("agent-a", ActorKind.SERVICE), role=ApiRole.AGENT)
    assert (
        claim_once(
            agent_ctx, AgentClaim(version=__version__, free_kinds=(SlotKind.PYTHON,)), agent_id
        )
        is None
    )
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STATUS AS status,ERROR_MESSAGE AS message,LOG_SUMMARY AS task_log "
                "FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).one()
    assert row.status == "CANCELLED"
    assert "default" in row.message and "not permitted" in row.message
    assert row.task_log == row.message


@pytest.mark.parametrize("ending", ["lease", "ended"])
def test_attempt_credentials_are_fenced(agent_scene, ending):
    db, client, headers, _, _owner, _ = agent_scene
    attempt = queue(db, "PYTHON")
    reply = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["PYTHON"]},
    )
    assert reply.status_code == 200, reply.text
    credential = reply.json()["data"]["credential"]
    scoped = {"Authorization": f"Bearer {credential}"}
    response = client.post(
        "/api/v1/agent/log",
        headers=scoped,
        json={"version": __version__, "attempt_id": attempt, "sequence": 0, "content": "own log"},
    )
    assert response.status_code == 200, response.text
    response = client.post(
        "/api/v1/agent/log",
        headers=scoped,
        json={
            "version": __version__,
            "attempt_id": attempt + 1,
            "sequence": 0,
            "content": "foreign log",
        },
    )
    assert response.status_code == 403, response.text
    assert (
        client.post(
            "/api/v1/agent/claim",
            headers=scoped,
            json={"version": __version__, "free_kinds": ["PYTHON"]},
        ).status_code
        == 403
    )
    renewal = {"version": __version__, "attempts": [attempt], "resources": encode(resources())}
    renewed = client.post("/api/v1/agent/renew", headers=scoped, json=renewal)
    assert renewed.status_code == 200, renewed.text
    assert renewed.json()["data"]["renewed"] == [attempt]
    renewal["attempts"] = [attempt, attempt + 1]
    assert client.post("/api/v1/agent/renew", headers=scoped, json=renewal).status_code == 403
    with db.engine.begin() as conn:
        row = conn.execute(
            text("SELECT TOKEN_SHA256 AS digest FROM CFG_API_TOKENS WHERE ATTEMPT_ID=:id"),
            {"id": attempt},
        ).one()
        assert row.digest == sha256_hex(credential.encode())
        if ending == "lease":
            conn.execute(
                text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:expired WHERE ATTEMPT_ID=:id"),
                {"id": attempt, "expired": datetime.now(UTC) - timedelta(seconds=1)},
            )
    if ending == "ended":
        assert (
            post(agent_scene, "report", attempt_id=attempt, operation="START", pid=123).status_code
            == 200
        )
        assert (
            post(
                agent_scene,
                "report",
                attempt_id=attempt,
                operation="END",
                status="SUCCESS",
                exit_code=0,
            ).status_code
            == 200
        )
    assert (
        client.post(
            "/api/v1/agent/log",
            headers=scoped,
            json={
                "version": __version__,
                "attempt_id": attempt,
                "sequence": 1,
                "content": "expired",
            },
        ).status_code
        == 401
    )


def test_attempt_renewal_at_lease_boundary_is_refused(agent_scene, monkeypatch):
    from etl_craft.services.operations import agents

    db, client, headers, _, _, _ = agent_scene
    attempt = queue(db, "PYTHON")
    claim = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["PYTHON"]},
    )
    credential = claim.json()["data"]["credential"]
    original = agents.fence

    def expires_after_fence(conn, attempt_id, owner):
        result = original(conn, attempt_id, owner)
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:expired WHERE ATTEMPT_ID=:id"),
            {"expired": datetime.now(UTC) - timedelta(seconds=1), "id": attempt_id},
        )
        return result

    monkeypatch.setattr(agents, "fence", expires_after_fence)
    response = client.post(
        "/api/v1/agent/renew",
        headers={"Authorization": f"Bearer {credential}"},
        json={"version": __version__, "attempts": [attempt], "resources": encode(resources())},
    )
    assert response.status_code == 409, response.text
    for detail in (f"attempt {attempt}", "lease expired", "expected a live lease", "reconcile"):
        assert detail in response.text


def test_agent_start_returns_the_exact_recorded_microsecond_clock(agent_scene):
    from etl_craft.core.time import as_utc

    db, _, _, _, _, _ = agent_scene
    attempt = claim(agent_scene)
    response = post(agent_scene, "report", attempt_id=attempt, operation="START", pid=123)
    assert response.status_code == 200, response.text
    with db.engine.connect() as conn:
        recorded = conn.execute(
            text("SELECT STARTED_AT AS started_at FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
            {"id": attempt},
        ).scalar_one()
    assert as_utc(response.json()["data"]["started_at"]) == recorded
    repeated = post(agent_scene, "report", attempt_id=attempt, operation="START", pid=123)
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["data"]["started_at"] == response.json()["data"]["started_at"]
    with db.engine.begin() as conn:
        task = conn.execute(
            text(
                "SELECT t.TASK_ID AS task_id FROM AUD_TASK_RUNS t JOIN AUD_TASK_ATTEMPTS a "
                "ON a.TASK_RUN_ID=t.TASK_RUN_ID WHERE a.ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO SYS_TASK_OFFSETS "
                "(TASK_ID,OFFSET_TYPE,OFFSET_VALUE,OFFSET_SAVED_AT) "
                "VALUES (:task,'NUMBER','1',:future)"
            ),
            {"task": task, "future": datetime.now(UTC) + timedelta(days=1)},
        )
    refused = post(agent_scene, "report", attempt_id=attempt, operation="START", pid=123)
    assert refused.status_code == 409, refused.text
    assert "Engine DB clock" in refused.text and "restore the Engine DB clock" in refused.text
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STARTED_AT AS started_at,STATUS AS status "
                "FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).one()
        assert row.started_at == recorded and row.status == AttemptStatus.RUNNING


@pytest.mark.parametrize(
    "refusal",
    [
        "none",
        "wrong-attempt",
        "other-run",
        "expired",
        "user-token",
        "pool-token",
        "refused-downstream",
        "hash-mismatch",
        "stalled",
    ],
)
def test_upload_content_is_fenced_to_its_attempt_and_run(agent_scene, refusal):
    db, client, pool, user, _, config = agent_scene
    attempt = queue(db, "PYTHON" if refusal == "refused-downstream" else "FILE_VALIDATION")
    response = client.post(
        "/api/v1/agent/claim", headers=pool, json={"version": __version__, "free_kinds": ["PYTHON"]}
    )
    assert response.status_code == 200, response.text
    credential = response.json()["data"]["credential"]
    headers = {"Authorization": f"Bearer {credential}"}
    with db.engine.begin() as conn:
        run = conn.execute(
            text("SELECT PIPELINE_RUN_ID AS run_id FROM AUD_PIPELINE_RUNS")
        ).scalar_one()
        pipeline = conn.execute(
            text("SELECT PIPELINE_ID AS pipeline_id FROM CFG_PIPELINES")
        ).scalar_one()
        upload_run = run
        if refusal == "other-run":
            other = add_pipeline(conn, "Other")
            upload_run = transitions.create_run(conn, other, SYSTEM_ACTOR)
        upload_id = conn.execute(
            text(
                "INSERT INTO AUD_ACTIONS (REQUESTED_BY,REQUESTED_BY_TYPE,HOST,COMMAND,ARGUMENTS,"
                "OUTCOME) "
                "VALUES ('person','USER','test','upload','{\"pipeline_code\":\"P\"}','SUCCESS') "
                "RETURNING ACTION_ID AS action_id"
            )
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO AUD_UPLOADS "
                "(UPLOAD_ID,PIPELINE_ID,UPLOADED_BY,FILE_NAME,STORED_NAME,SHA256,SIZE_BYTES,"
                "PIPELINE_RUN_ID,STATUS,UPLOADED_AT) VALUES "
                "(:upload,:pipeline,'person','data.csv',:stored_name,"
                ":sha,8,:run,:status,:now)"
            ),
            {
                "upload": upload_id,
                "stored_name": f"{upload_id}-data.csv",
                "pipeline": pipeline,
                "run": upload_run,
                "sha": sha256_hex(b"id|name\n"),
                "status": "REFUSED" if refusal == "refused-downstream" else "QUEUED",
                "now": datetime.now(UTC),
            },
        )
        if refusal == "expired":
            conn.execute(
                text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past"),
                {"past": datetime.now(UTC) - timedelta(seconds=1)},
            )
    folder = config.host_dir / "uploads" / "P"
    folder.mkdir(parents=True)
    content = b"changed" if refusal == "hash-mismatch" else b"id|name\n"
    (folder / f"{upload_id}-data.csv").write_bytes(content)
    if refusal == "wrong-attempt":
        attempt += 1
    if refusal == "user-token":
        headers = user
    if refusal == "pool-token":
        headers = pool
    url = f"/api/v1/agent/uploads/{upload_id}/content?version={__version__}&attempt_id={attempt}"
    if refusal == "stalled":
        import psutil

        from etl_craft.engine import upload_files
        from etl_craft.engine.upload_storage import storage_lock
        from fixtures.races import paused_after

        replies = []
        path = str(folder / f"{upload_id}-data.csv")
        with (
            paused_after(
                lambda: replies.append(client.get(url, headers=headers)),
                owner=upload_files,
                name="_require",
                when=lambda *args, **kwargs: any(
                    f.path == path for f in psutil.Process().open_files()
                ),
            ),
            storage_lock(config, upload_id, wait_seconds=0.1),
        ):
            pass
        response = replies[0]
    else:
        response = client.get(url, headers=headers)
    if refusal == "hash-mismatch":
        assert response.status_code == 409, response.text
        for expected in [
            str(upload_id),
            "SHA-256",
            sha256_hex(b"id|name\n"),
            sha256_hex(content),
            "upload the file again",
        ]:
            assert expected in response.text
        assert str(config.host_dir) not in response.text
    elif refusal in {"none", "stalled"}:
        assert response.status_code == 200, response.text
        assert response.content == b"id|name\n"
        assert str(config.host_dir) not in str(response.headers)
    else:
        assert response.status_code in {401, 403}, response.text
        for expected in [str(upload_id), str(attempt), "run", "expected"]:
            assert expected in response.text


def test_only_a_live_script_attempt_can_request_host_erasure(agent_scene):
    attempt = claim(agent_scene, "PYTHON", TARGET_OBJECT="ds.people")
    answer = post(
        agent_scene, "report", attempt_id=attempt, operation="ERASURE", target="ds.people"
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["data"]["tables"] == []
    db, _, _, _, _, _ = agent_scene
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past WHERE ATTEMPT_ID=:id"),
            {"past": datetime.now(UTC) - timedelta(seconds=1), "id": attempt},
        )
    refused = post(
        agent_scene, "report", attempt_id=attempt, operation="ERASURE", target="ds.people"
    )
    assert refused.status_code == 409


def test_keyed_erasure_resumes_after_uncertain_commit(agent_scene, monkeypatch):
    from etl_craft.core.erasure import ErasedTable, ErasureReport
    from etl_craft.services.operations import agent_reports

    db, _, _, _, _, _ = agent_scene
    attempt = claim(agent_scene, "PYTHON", TARGET_OBJECT="ds.people")
    calls = []

    def erase(store, target):
        calls.append(target)
        if len(calls) == 1:
            raise TimeoutError("warehouse committed before the response was recorded")
        return ErasureReport((ErasedTable(target, "person", "a" * 64, 0),))

    monkeypatch.setattr(agent_reports, "store_erase_written", erase)
    request = {
        "attempt_id": attempt,
        "operation": "ERASURE",
        "target": "ds.people",
        "request_key": "erasure-once",
    }
    with pytest.raises(TimeoutError, match="warehouse committed"):
        post(agent_scene, "report", **request)
    recovered = post(agent_scene, "report", **request)
    repeated = post(agent_scene, "report", **request)
    assert recovered.status_code == repeated.status_code == 200
    assert recovered.json() == repeated.json()
    assert recovered.json()["data"]["tables"][0]["rows"] == 0
    assert calls == ["ds.people", "ds.people"]
    with db.engine.connect() as conn:
        import json

        result = conn.execute(
            text(
                "SELECT RESULT AS result FROM SYS_AGENT_REQUEST_RECEIPTS "
                "WHERE REQUEST_KEY='erasure-once' AND COMPLETED_FLAG='Y'"
            )
        ).scalar_one()
    assert json.loads(result)["retried"] is True
    assert json.loads(result)["retry_deleted_rows"] == 0


def test_a_sql_attempt_cannot_request_host_erasure(agent_scene):
    attempt = claim(agent_scene, "SQL", TARGET_OBJECT="ds.people")
    answer = post(
        agent_scene, "report", attempt_id=attempt, operation="ERASURE", target="ds.people"
    )
    assert answer.status_code == 403
    assert "expected PYTHON" in answer.text


def test_target_lock_only_carries_its_registered_erasure_inputs(agent_scene, monkeypatch):
    from etl_craft.config.targets import active_catalog
    from etl_craft.core.erasure import ErasureEntry, ErasureFilter
    from etl_craft.engine import erasure_inputs, locks

    _, _, _, _, _, config = agent_scene
    seen = []

    def entries(conn, table):
        seen.append(table)
        return (ErasureEntry(table, "person", "private-key", "h"),)

    monkeypatch.setattr(erasure_inputs, "target_entries", entries)
    attempt = claim(agent_scene, "SQL", SQL_ACTION="APPEND_TABLE", TARGET_OBJECT="ds.people")
    catalog = active_catalog(config)
    other = post(
        agent_scene,
        "report",
        attempt_id=attempt,
        operation="LOCK",
        lock_key=locks.target("ds.other", catalog).key,
    )
    assert other.status_code == 403 and seen == []
    answer = post(
        agent_scene,
        "report",
        attempt_id=attempt,
        operation="LOCK",
        lock_key=locks.target("ds.people", catalog).key,
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["data"]["erasure_inputs"] == [
        encode(ErasureFilter("person", ("private-key",)))
    ]
    assert seen == [f"{catalog}.ds.people"]


def test_twelve_registered_writers_need_no_separate_erasure_report(agent_scene):
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from etl_craft.agent.task_store import RemoteTaskStore
    from etl_craft.config.privacy import privacy_secret
    from etl_craft.core.enums import AgentReport
    from etl_craft.core.privacy import PrivacyDomain, digest
    from etl_craft.core.time import as_utc
    from etl_craft.handlers import sql
    from etl_craft.handlers.registry import TaskContext
    from etl_craft.services.operations.agent_models import AgentReply
    from etl_craft.services.operations.serialization import from_json
    from etl_craft.warehouse.connection import build_warehouse_engine

    db, client, _, _, _, config = agent_scene
    admin = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    key_check = digest(privacy_secret(config), PrivacyDomain.CHECK)
    targets = [f"registered_{i}" for i in range(12)]
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "WAVE")
        conn.execute(text("UPDATE CFG_PROJECTS SET MAX_RUNNING_TASKS=12 WHERE PROJECT_ID=1"))
        conn.execute(
            text("UPDATE CFG_PIPELINES SET MAX_PARALLEL_TASKS=12 WHERE PIPELINE_ID=:id"),
            {"id": pipeline},
        )
        tasks = []
        for target in targets:
            task = add_task(
                conn,
                pipeline,
                target,
                SQL_ACTION="CREATE_TABLE",
                TARGET_OBJECT=f"main.{target}",
                SELECT_QUERY="SELECT 'private-wave-key' AS person, 1 AS n UNION ALL SELECT NULL, 2",
            )
            tasks.append(task)
            conn.execute(
                text(
                    "INSERT INTO AUD_ERASURE_SUBJECTS "
                    "(PROJECT_ID,TABLE_NAME,COLUMN_NAME,SUBJECT_KEY,KEY_HMAC,REASON,"
                    "CREATED_BY,CREATED_AT,PRIVACY_KEY_CHECK) VALUES "
                    "(1,:target,'person','private-wave-key',:digest,'request','owner',:now,:check)"
                ),
                {
                    "target": f"w.main.{target}",
                    "digest": "a" * 64,
                    "now": datetime.now(UTC),
                    "check": key_check,
                },
            )

        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        for task in tasks:
            summary = transitions.find_or_create_task_run(conn, task, run)
            transitions.queue_attempt(conn, summary.task_run_id, SYSTEM_ACTOR)

    leases = []
    for target in targets:
        token = invoke(
            admin,
            ActionName.TOKEN_CREATE,
            TokenCreate(name=target, role=ApiRole.AGENT, pool="default"),
        )
        headers = {"Authorization": f"Bearer {token.token}"}
        registered = client.post(
            "/api/v1/agent/register",
            headers=headers,
            json={
                "version": __version__,
                "pool": "default",
                "resources": encode(resources(node=target, host=target)),
            },
        )
        assert registered.status_code == 200, registered.text
        response = client.post(
            "/api/v1/agent/claim",
            headers=headers,
            json={"version": __version__, "free_kinds": ["WAREHOUSE"]},
        )
        assert response.status_code == 200, response.text
        lease = response.json()["data"]
        assert lease is not None, response.text
        leases.append(lease)

    ready = Barrier(len(targets))

    def write(lease):
        credential = {"Authorization": "Bearer " + lease["credential"]}
        reports = Counter()

        class Client:
            def call(self, action, request, timeout=None):
                reports[request.operation.value] += 1
                answer = client.post(
                    "/api/v1/agent/report", headers=credential, json=encode(request)
                )
                assert answer.status_code == 200, answer.text
                return AgentReply(answer.json()["data"])

        context = from_json(TaskContext, lease["task"] | {"config": encode(config)})
        store = RemoteTaskStore(Client(), context.attempt_id, lambda _: None, lease["holder_id"])
        started = store.call(replace(store.request(AgentReport.START), pid=123))
        ready.wait(timeout=30)
        result = sql.run(replace(context, started_at=as_utc(started["started_at"])), store)
        assert result.insert_count == 1
        assert reports["ERASURE_FILTERS"] == 0
        assert reports["LOCK"] >= 1

    with ThreadPoolExecutor(max_workers=len(targets)) as workers:
        list(workers.map(write, leases))

    warehouse = build_warehouse_engine(config)
    try:
        with warehouse.connect() as conn:
            for target in targets:
                assert conn.execute(
                    text(f"SELECT person AS person, n AS n FROM main.{target}")
                ).one() == (None, 2)
    finally:
        warehouse.dispose()


def test_host_erasure_binds_locks_and_sessions_to_the_fenced_attempt(agent_scene, monkeypatch):
    from etl_craft.core.erasure import ErasureEntry, ErasureReport
    from etl_craft.engine import erasure_inputs, resource_locks
    from etl_craft.handlers import erasure

    attempt = claim(agent_scene, "PYTHON", TARGET_OBJECT="ds.people")
    seen = []

    def applied(engine, config, entries, *, store, only):
        holder = resource_locks.current_holder("fallback")
        assert holder.attempt_id == attempt
        assert holder.holder_id == store.identity.holder_id
        assert holder.owner == store.identity.owner
        assert resource_locks.holder_tag(holder.holder_id) == store.session_tag
        assert holder.parameters()["attempt_id"] == attempt
        assert only.lower().endswith("ds.people")
        store.state()
        seen.append(holder.holder_id)
        return ErasureReport()

    entry = ErasureEntry("warehouse.ds.people", "person", "private-key", "a" * 64)
    monkeypatch.setattr(erasure_inputs, "target_entries", lambda conn, table: (entry,))
    monkeypatch.setattr(erasure, "apply_entries", applied)
    answer = post(
        agent_scene, "report", attempt_id=attempt, operation="ERASURE", target="ds.people"
    )
    assert answer.status_code == 200, answer.text
    assert len(seen) == 1


def test_host_erasure_reads_only_the_attempts_project_register(agent_scene, monkeypatch):
    from etl_craft.core.erasure import ErasureReport
    from etl_craft.engine.queries import statement
    from etl_craft.engine.repository.pipelines import current_project_id, selected_project
    from etl_craft.handlers import erasure

    db, client, headers, _, _, _ = agent_scene
    with db.engine.begin() as conn:
        project = conn.execute(
            text(
                "INSERT INTO CFG_PROJECTS (PROJECT_CODE,PROJECT_NAME,DEFAULT_POOL) "
                "VALUES ('tenant','Tenant','default') RETURNING PROJECT_ID AS project_id"
            )
        ).scalar_one()
        for identity, digest in ((1, "a" * 64), (project, "b" * 64)):
            conn.execute(
                text(
                    "INSERT INTO AUD_ERASURE_SUBJECTS "
                    "(PROJECT_ID,TABLE_NAME,COLUMN_NAME,SUBJECT_KEY,KEY_HMAC,REASON,"
                    "CREATED_BY,CREATED_AT,PRIVACY_KEY_CHECK) VALUES "
                    "(:project,'warehouse.ds.people','person',:key,:digest,'request','owner',:now,:check)"
                ),
                {
                    "project": identity,
                    "key": f"private-{identity}",
                    "digest": digest,
                    "check": "c" * 64,
                    "now": datetime.now(UTC),
                },
            )
    with selected_project(project), db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "TENANT_ERASURE", project_id=project)
        task = add_task(conn, pipeline, "LOAD", handler="PYTHON", TARGET_OBJECT="ds.people")
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
    claimed = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["PYTHON"]},
    )
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["data"]["task"]["attempt_id"] == attempt

    def applied(engine, config, entries, *, store, only):
        assert current_project_id() == project
        assert [entry.key_hmac for entry in entries] == ["b" * 64]
        with engine.connect() as conn:
            rows = (
                conn.execute(statement(conn, "erasure_entries"), {"all_entries": False})
                .mappings()
                .all()
            )
        assert {row["key_hmac"] for row in rows} == {"b" * 64}
        return ErasureReport()

    monkeypatch.setattr(erasure, "apply_entries", applied)
    answer = post(
        agent_scene, "report", attempt_id=attempt, operation="ERASURE", target="ds.people"
    )
    assert answer.status_code == 200, answer.text
    assert "private-" not in answer.text


def protected_claim(scene, project_id=None, *, validation=None):
    from etl_craft.config.targets import active_catalog
    from etl_craft.engine import locks
    from etl_craft.engine.repository.pipelines import selected_project

    db, client, headers, _, _, config = scene
    with selected_project(project_id), db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "PROTECTED", project_id=project_id)
        task = add_task(conn, pipeline, "write", TARGET_OBJECT="main.people")
        validator = (
            add_task(conn, pipeline, "validate", "FILE_VALIDATION")
            if validation is not None
            else None
        )
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        if validator is not None:
            checked = transitions.find_or_create_task_run(conn, validator, run).task_run_id
            if validation:
                accepted = transitions.queue_attempt(conn, checked, SYSTEM_ACTOR)
                transitions.claim_attempt(
                    conn,
                    accepted,
                    SYSTEM_ACTOR,
                    owner="validator",
                    lease_expires_at=datetime.now(UTC) + timedelta(seconds=60),
                )
                transitions.finish_attempt(
                    conn, accepted, AttemptStatus.SUCCESS, SYSTEM_ACTOR, owner="validator"
                )
            transitions.finish_task_run(conn, checked, status="SUCCESS")
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
    reply = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["WAREHOUSE"]},
    )
    assert reply.status_code == 200, reply.text
    credential = reply.json()["data"]["credential"]
    attempt_headers = {"Authorization": "Bearer " + credential}
    scene = (db, client, attempt_headers, scene[3], scene[4], config)
    key = locks.target("main.people", active_catalog(config)).key
    return scene, attempt, key


def protection_intent():
    return {
        "status": "PENDING",
        "events": [
            {
                "kind": "WRITE",
                "key_hash": "a" * 32,
                "columns": ["name"],
                "value_hashes": ["b" * 32],
            }
        ],
    }


def test_protection_reports_require_admitted_target_live_lock_and_fenced_credential(agent_scene):
    scene, attempt, key = protected_claim(agent_scene)
    fields = {"attempt_id": attempt, "operation": "PROTECTION_EVENT", "target": "main.people"}
    refused = post(scene, "report", **fields, protection=protection_intent())
    assert refused.status_code == 409 and "lock" in refused.text, refused.text
    assert (
        post(scene, "report", attempt_id=attempt, operation="LOCK", lock_key=key).status_code == 200
    )
    wrong = post(
        scene, "report", **{**fields, "target": "main.other"}, protection=protection_intent()
    )
    assert wrong.status_code == 403 and "admitted" in wrong.text, wrong.text
    pending = post(scene, "report", **fields, protection=protection_intent())
    assert pending.status_code == 200, pending.text
    request = pending.json()["data"]
    cross_attempt = post(
        scene,
        "report",
        **{**fields, "attempt_id": attempt + 1000},
        protection={"status": "COMMITTED", "request_id": request},
    )
    assert cross_attempt.status_code in {401, 403, 409}, cross_attempt.text
    quoted = post(
        scene,
        "report",
        attempt_id=attempt,
        operation="PROTECTION_READ",
        target='"main"."people"',
    )
    assert quoted.status_code == 200, quoted.text
    page = post(
        scene, "report", attempt_id=attempt, operation="PROTECTION_READ", target="main.people"
    )
    assert page.status_code == 200, page.text
    assert page.json()["data"]["records"][0]["request_id"] == request
    final = {"status": "COMMITTED", "request_id": request}
    assert post(scene, "report", **fields, protection=final).status_code == 200
    assert post(scene, "report", **fields, protection=final).status_code == 200
    db = scene[0]
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past WHERE ATTEMPT_ID=:id"),
            {"past": datetime.now(UTC) - timedelta(seconds=60), "id": attempt},
        )
    stale = post(scene, "report", **fields, protection=protection_intent())
    assert stale.status_code in {401, 409}, stale.text


@pytest.mark.parametrize("bad", ["raw_field", "raw_hash", "batch", "columns", "request"])
@pytest.mark.parametrize("operation", ["PROTECTION_EVENT", "PROTECTION_READ"])
def test_protection_report_schema_refuses_values_and_oversized_lists(
    agent_scene, bad, operation, caplog
):
    from etl_craft.core.protection import MAX_PROTECTION_COLUMNS, MAX_PROTECTION_EVENTS

    scene, attempt, key = protected_claim(agent_scene)
    assert (
        post(scene, "report", attempt_id=attempt, operation="LOCK", lock_key=key).status_code == 200
    )
    intent = protection_intent()
    if bad == "raw_field":
        intent["events"][0]["value"] = "private-business-value"
    elif bad == "raw_hash":
        intent["events"][0]["value_hashes"] = ["private-business-value"]
    elif bad == "batch":
        intent["events"] *= MAX_PROTECTION_EVENTS + 1
    elif bad == "request":
        intent["request_id"] = "a" * 32
    else:
        intent["events"][0]["columns"] = [f"c_{i}" for i in range(MAX_PROTECTION_COLUMNS + 1)]
        intent["events"][0]["value_hashes"] = ["b" * 32] * (MAX_PROTECTION_COLUMNS + 1)
    if operation == "PROTECTION_READ":
        from uuid import uuid4

        candidate = {
            "request_id": str(uuid4()),
            "columns": intent["events"][0]["columns"],
            "hashes": ["a" * 32],
            "cursor": 0,
        }
        if bad == "raw_field":
            candidate["value"] = "private-business-value"
        elif bad == "raw_hash":
            candidate["hashes"] = ["private-business-value"]
        elif bad == "batch":
            candidate["hashes"] *= MAX_PROTECTION_EVENTS + 1
        elif bad == "request":
            candidate["request_id"] = "a" * 32
        payload = {"protection_candidates": candidate}
    else:
        payload = {"protection": intent}
    refused = post(
        scene, "report", attempt_id=attempt, operation=operation, target="main.people", **payload
    )
    assert refused.status_code == 400, refused.text
    assert "private-business-value" not in refused.text + caplog.text
    assert "a" * 32 not in refused.text + caplog.text
    with scene[0].engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM AUD_PROTECTION_EVENTS")).scalar_one() == 0


def test_protection_reports_derive_project_from_the_admitted_run(agent_scene):
    from etl_craft.core.enums_protection import ProtectionKind, ProtectionStatus
    from etl_craft.core.protection import ProtectionEvent, ProtectionReport
    from etl_craft.engine.protection_events import append as append_event
    from etl_craft.engine.protection_events import target_identity

    db = agent_scene[0]
    with db.engine.begin() as conn:
        project = conn.execute(
            text(
                "INSERT INTO CFG_PROJECTS (PROJECT_CODE,PROJECT_NAME,DEFAULT_POOL) "
                "VALUES ('tenant','Tenant','default') RETURNING PROJECT_ID AS project_id"
            )
        ).scalar_one()
        with selected_project(1):
            default_request = append_event(
                conn,
                target_identity(agent_scene[-1], "main.people")[0],
                ProtectionReport(
                    ProtectionStatus.PENDING,
                    (ProtectionEvent(ProtectionKind.WRITE, "c" * 32, ("name",), ("d" * 32,)),),
                ),
                None,
                privacy_key="test-only-project-privacy",
            )
    scene, attempt, key = protected_claim(agent_scene, project_id=project)
    assert (
        post(scene, "report", attempt_id=attempt, operation="LOCK", lock_key=key).status_code == 200
    )
    pending = post(
        scene,
        "report",
        attempt_id=attempt,
        operation="PROTECTION_EVENT",
        target="main.people",
        protection=protection_intent(),
    )
    assert pending.status_code == 200, pending.text
    request = pending.json()["data"]
    page = post(
        scene, "report", attempt_id=attempt, operation="PROTECTION_READ", target="main.people"
    )
    assert page.status_code == 200, page.text
    assert {r["request_id"] for r in page.json()["data"]["records"]} == {request}
    final = post(
        scene,
        "report",
        attempt_id=attempt,
        operation="PROTECTION_EVENT",
        target="main.people",
        protection={"status": "COMMITTED", "request_id": request},
    )
    assert final.status_code == 200, final.text
    with db.engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT PROJECT_ID AS project_id,CREATED_BY AS created_by,"
                    "REQUEST_ID AS request_id,"
                    "STATUS AS status FROM AUD_PROTECTION_EVENTS ORDER BY PROTECTION_EVENT_ID"
                )
            )
            .mappings()
            .all()
        )
    assert {r["project_id"] for r in rows if r["request_id"] == request} == {project}
    assert {r["created_by"] for r in rows if r["request_id"] == request} == {SYSTEM_ACTOR.name}
    assert [r["status"] for r in rows if r["request_id"] == default_request] == ["PENDING"]


def test_protection_agent_cannot_invent_an_accepted_upload(agent_scene):
    scene, attempt, key = protected_claim(agent_scene)
    assert (
        post(scene, "report", attempt_id=attempt, operation="LOCK", lock_key=key).status_code == 200
    )
    intent = protection_intent() | {"upload_id": 999999}
    response = post(
        scene,
        "report",
        attempt_id=attempt,
        operation="PROTECTION_EVENT",
        target="main.people",
        protection=intent,
    )
    assert response.status_code == 403, response.text
    for part in (str(attempt), "people", "999999", "verified accepted", "FILE_VALIDATION"):
        assert part in response.text, response.text
    with scene[0].engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM AUD_PROTECTION_EVENTS")).scalar_one() == 0


@pytest.mark.parametrize("case", ["accepted", "refused", "foreign_run", "unvalidated"])
def test_agent_upload_event_uses_only_its_verified_receipt_and_uploader(agent_scene, case):
    scene, attempt, key = protected_claim(agent_scene, validation=case != "unvalidated")
    db = scene[0]
    with db.engine.begin() as conn:
        identity = (
            conn.execute(
                text(
                    "SELECT t.PIPELINE_RUN_ID AS run_id,p.PIPELINE_ID AS pipeline_id "
                    "FROM AUD_TASK_ATTEMPTS a JOIN AUD_TASK_RUNS t "
                    "ON t.TASK_RUN_ID=a.TASK_RUN_ID "
                    "JOIN AUD_PIPELINE_RUNS p ON p.PIPELINE_RUN_ID=t.PIPELINE_RUN_ID "
                    "WHERE a.ATTEMPT_ID=:attempt"
                ),
                {"attempt": attempt},
            )
            .mappings()
            .one()
        )
        pipeline, run = identity["pipeline_id"], identity["run_id"]
        if case == "foreign_run":
            pipeline = add_pipeline(conn, "OTHER_RECEIPT")
            run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        upload = conn.execute(
            text(
                "INSERT INTO AUD_UPLOADS (PIPELINE_ID,UPLOADED_BY,FILE_NAME,STORED_NAME,SHA256,"
                "SIZE_BYTES,PIPELINE_RUN_ID,STATUS,UPLOADED_AT) "
                "VALUES (:pipeline,'person','data.csv','data.csv',:hash,1,:run,:status,:now) "
                "RETURNING UPLOAD_ID AS upload_id"
            ),
            {
                "pipeline": pipeline,
                "run": run,
                "status": "REFUSED" if case == "refused" else "QUEUED",
                "hash": "a" * 64,
                "now": datetime.now(UTC),
            },
        ).scalar_one()
    locked = post(scene, "report", attempt_id=attempt, operation="LOCK", lock_key=key)
    assert locked.status_code == 200, locked.text
    response = post(
        scene,
        "report",
        attempt_id=attempt,
        operation="PROTECTION_EVENT",
        target="main.people",
        protection=protection_intent() | {"upload_id": upload},
    )
    if case == "accepted":
        assert response.status_code == 200, response.text
        request = response.json()["data"]
        final = post(
            scene,
            "report",
            attempt_id=attempt,
            operation="PROTECTION_EVENT",
            target="main.people",
            protection={"status": "COMMITTED", "request_id": request},
        )
        assert final.status_code == 200, final.text
        with db.engine.connect() as conn:
            rows = (
                conn.execute(
                    text(
                        "SELECT UPLOAD_ID AS upload_id,CREATED_BY AS actor "
                        "FROM AUD_PROTECTION_EVENTS"
                    )
                )
                .mappings()
                .all()
            )
        assert len(rows) == 2
        assert all(row["upload_id"] == upload and row["actor"] == "person" for row in rows)
    else:
        assert response.status_code == 403, response.text
        assert "verified accepted upload" in response.text
        with db.engine.connect() as conn:
            assert (
                conn.execute(text("SELECT COUNT(*) FROM AUD_PROTECTION_EVENTS")).scalar_one() == 0
            )


@pytest.mark.parametrize("kind", ["HARD_DELETE", "ERASURE"])
@pytest.mark.parametrize("size", [1, 257])
def test_pending_deletion_candidates_match_without_disclosing_fingerprints(
    agent_scene, kind, caplog, size
):
    scene, attempt, lock = protected_claim(agent_scene)
    assert (
        post(scene, "report", attempt_id=attempt, operation="LOCK", lock_key=lock).status_code
        == 200
    )
    import json

    from etl_craft.core.enums_protection import ProtectionKind, ProtectionStatus
    from etl_craft.core.protection import ProtectionEvent, ProtectionReport
    from etl_craft.engine.protection_events import append, target_identity

    event = ProtectionEvent(ProtectionKind(kind), "a" * 32, ("name",), (None,))
    with scene[0].engine.begin() as conn, selected_project(1):
        target = target_identity(scene[-1], "main.people")[0]
        request = append(
            conn,
            target,
            ProtectionReport(ProtectionStatus.PENDING, (event,) * min(size, 256)),
            None,
            privacy_key="test-only-project-privacy",
        )
        if size > 256:
            append(
                conn,
                target,
                ProtectionReport(ProtectionStatus.PENDING, (event,), request),
                None,
                privacy_key="test-only-project-privacy",
            )
    query = {"request_id": request, "columns": ["name"], "hashes": ["a" * 32], "cursor": 0}
    answer = post(
        scene,
        "report",
        attempt_id=attempt,
        operation="PROTECTION_READ",
        target="main.people",
        protection_candidates=query,
    )
    assert answer.status_code == 200, answer.text
    assert len(answer.json()["data"]["matched"]) == min(size, 256)
    if size > 256:
        query["cursor"] = answer.json()["data"]["cursor"]
        next_page = post(
            scene,
            "report",
            attempt_id=attempt,
            operation="PROTECTION_READ",
            target="main.people",
            protection_candidates=query,
        )
        assert next_page.status_code == 200, next_page.text
        assert len(next_page.json()["data"]["matched"]) == 1
        assert next_page.json()["data"]["cursor"] is None
        assert "a" * 32 not in next_page.text
        query["cursor"] = 0
    assert "a" * 32 not in answer.text + caplog.text
    query["hashes"] = ["c" * 32]
    absent = post(
        scene,
        "report",
        attempt_id=attempt,
        operation="PROTECTION_READ",
        target="main.people",
        protection_candidates=query,
    )
    assert absent.status_code == 200
    assert absent.json()["data"]["matched"] == []
    wrong = post(
        scene,
        "report",
        attempt_id=attempt,
        operation="PROTECTION_READ",
        target="main.other",
        protection_candidates=query,
    )
    assert wrong.status_code == 403, wrong.text
    assert "admitted-target" in wrong.text
    agent_intent = post(
        scene,
        "report",
        attempt_id=attempt,
        operation="PROTECTION_EVENT",
        target="main.people",
        protection=protection_intent(),
    )
    assert agent_intent.status_code == 200, agent_intent.text
    with scene[0].engine.connect() as conn:
        rows = (
            conn.execute(text("SELECT KEY_HASH AS key_hash FROM AUD_PROTECTION_EVENTS"))
            .scalars()
            .all()
        )
        values = (
            conn.execute(text("SELECT VALUE_HASHES AS value_hashes FROM AUD_PROTECTION_EVENTS"))
            .scalars()
            .all()
        )
    assert "test-only-project-privacy" not in (
        answer.text + agent_intent.text + caplog.text + str(rows) + str(values)
    )
    assert "b" * 32 not in str(values)
    assert all(len(value) == 64 for row in values for value in json.loads(row) if value is not None)
    assert len(rows) == size + 1 and len(set(rows)) == 1
    assert all(len(value) == 64 for value in rows)
    assert "a" * 32 not in str(rows)
    with scene[0].engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past WHERE ATTEMPT_ID=:attempt"),
            {"past": datetime.now(UTC) - timedelta(seconds=60), "attempt": attempt},
        )
    stale = post(
        scene,
        "report",
        attempt_id=attempt,
        operation="PROTECTION_READ",
        target="main.people",
        protection_candidates=query,
    )
    assert stale.status_code in {401, 409}, stale.text


def test_project_two_agent_setup_and_merge_keep_contracts_isolated(agent_scene, monkeypatch):
    from etl_craft.agent.task_store import RemoteTaskStore
    from etl_craft.core.counts import Counts
    from etl_craft.core.enums import AgentReport
    from etl_craft.core.time import as_utc
    from etl_craft.engine.repository.hash_versions import fetch_hash_version, save_hash_version
    from etl_craft.engine.repository.pipelines import current_project_id, selected_project
    from etl_craft.handlers import sql
    from etl_craft.handlers.registry import TaskContext
    from etl_craft.services.operations import agent_reports
    from etl_craft.services.operations.agent_models import AgentReply
    from etl_craft.services.operations.serialization import from_json
    from etl_craft.warehouse.connection import build_warehouse_engine
    from fixtures.actions import act

    db, client, headers, _, _, config = agent_scene
    admin = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    act(admin, ActionName.PROJECT_ADD, project="second", reason="Agent isolation fixture")
    with db.engine.begin() as conn:
        project = conn.execute(
            text("SELECT PROJECT_ID AS project_id FROM CFG_PROJECTS WHERE PROJECT_CODE='second'")
        ).scalar_one()
        with selected_project(project):
            pipeline = add_pipeline(conn, "P", project_id=project)
            setup = add_task(
                conn,
                pipeline,
                "setup",
                SQL_ACTION="SETUP_TABLE",
                TARGET_OBJECT="main.people",
                SETUP_FOR="SCD1_MERGE",
            )
            add_source_column(conn, "main.people", "id", "INTEGER", 1)
            add_source_column(conn, "main.people", "name", "VARCHAR", 2)
            merge = add_task(
                conn,
                pipeline,
                "merge",
                SQL_ACTION="SCD1_MERGE",
                TARGET_OBJECT="main.people",
                MERGE_KEY="id",
                MERGE_COMPARE_COLUMNS="name",
                SELECT_QUERY="SELECT 1 AS id, 'Ann' AS name",
            )
            run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        with selected_project(1):
            save_hash_version(conn, "w.main.people", 1)
    lock = agent_reports._lock

    def scoped_lock(*args):
        assert current_project_id() == project
        return lock(*args)

    monkeypatch.setattr(agent_reports, "_lock", scoped_lock)
    denied_token = act(admin, ActionName.TOKEN_CREATE, name="ungranted", role=ApiRole.DEVELOPER)
    refused = client.post(
        "/api/v1/projects/second/rehash",
        headers={"Authorization": "Bearer " + denied_token.token},
        json={"target": "main.people"},
    )
    assert refused.status_code == 404, refused.text
    assert "second" in refused.text
    for task_id in (setup, merge):
        with db.engine.begin() as conn:
            task_run = transitions.find_or_create_task_run(conn, task_id, run).task_run_id
            attempt = transitions.queue_attempt(conn, task_run, SYSTEM_ACTOR)
        response = client.post(
            "/api/v1/agent/claim",
            headers=headers,
            json={"version": __version__, "free_kinds": ["WAREHOUSE"]},
        )
        assert response.status_code == 200, response.text
        claim = response.json()["data"]
        assert claim["task"]["attempt_id"] == attempt
        credential = {"Authorization": "Bearer " + claim["credential"]}

        class Client:
            def __init__(self, credential):
                self.credential = credential

            def call(self, action, request, timeout=None):
                reply = client.post(
                    "/api/v1/agent/report", headers=self.credential, json=encode(request)
                )
                assert reply.status_code == 200, reply.text
                return AgentReply(reply.json()["data"])

        store = RemoteTaskStore(Client(credential), attempt, lambda _: None, claim["holder_id"])
        started = store.call(replace(store.request(AgentReport.START), pid=123))
        context = from_json(TaskContext, claim["task"] | {"config": encode(config)})
        context = replace(context, started_at=as_utc(started["started_at"]))
        result = sql.run(context, store)
        ended = client.post(
            "/api/v1/agent/report",
            headers=credential,
            json=encode(
                replace(
                    store.request(AgentReport.END),
                    status=AttemptStatus.SUCCESS,
                    counts=Counts(**result.parameters()),
                )
            ),
        )
        assert ended.status_code == 200, ended.text
    warehouse = build_warehouse_engine(config)
    try:
        with warehouse.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT id AS id, name AS name, ec_pipeline_id AS pipeline_id FROM main.people"
                )
            ).one()
            assert row.id == 1 and row.name == "Ann" and row.pipeline_id == pipeline
    finally:
        warehouse.dispose()
    with db.engine.connect() as conn:
        with selected_project(project):
            assert fetch_hash_version(conn, "w.main.people") == 2
        with selected_project(1):
            assert fetch_hash_version(conn, "w.main.people") == 1
        rows = conn.execute(
            text("SELECT PROJECT_ID AS project_id FROM SYS_TARGETS WHERE HASH_VERSION=2")
        ).all()
        assert rows and all(row.project_id == project for row in rows)
        assert (
            conn.execute(
                text(
                    "SELECT COUNT(*) AS n FROM AUD_TASK_RUNS l "
                    "JOIN CFG_TASKS t ON t.TASK_ID=l.TASK_ID "
                    "JOIN CFG_PIPELINES p ON p.PIPELINE_ID=t.PIPELINE_ID "
                    "WHERE l.PIPELINE_RUN_ID=:run AND p.PROJECT_ID<>:project"
                ),
                {"run": run, "project": project},
            ).scalar_one()
            == 0
        )


@pytest.mark.parametrize("status", ["SUCCESS", "FAILED", "TIMED_OUT", "CANCELLED"])
@pytest.mark.parametrize("queries_ended", [False, True])
def test_every_observed_agent_ending_records_only_verified_evidence(
    agent_scene, status, queries_ended
):
    db, _, _, _, _, _ = agent_scene
    attempt = claim(agent_scene)
    started = post(
        agent_scene,
        "report",
        attempt_id=attempt,
        operation="START",
        pid=123,
        process_start="recorded-process-birth",
    )
    assert started.status_code == 200, started.text
    ended = post(
        agent_scene,
        "report",
        attempt_id=attempt,
        operation="END",
        status=status,
        pid=123,
        process_start="recorded-process-birth",
        queries_ended=queries_ended,
    )
    assert ended.status_code == 200, ended.text
    with db.engine.connect() as conn:
        rows = (
            conn.execute(
                text(
                    "SELECT CHECKED_PART AS kind,CONFIRMATION_TYPE AS evidence_kind,CONFIRMED_BY "
                    "AS actor "
                    "FROM AUD_ATTEMPT_END_CHECKS WHERE ATTEMPT_ID=:id"
                ),
                {"id": attempt},
            )
            .mappings()
            .all()
        )
    assert {r["kind"] for r in rows} == ({"PROCESS", "QUERIES"} if queries_ended else {"PROCESS"})

    assert all(row["evidence_kind"] == "VERIFIED" and row["actor"] for row in rows)
    if status in ("SUCCESS", "FAILED", "TIMED_OUT", "CANCELLED"):
        from etl_craft.core.enums import OffsetType
        from etl_craft.core.time import as_utc
        from etl_craft.engine.repository.offsets import StoredOffset
        from etl_craft.engine.timestamp_windows import WindowDefinition, admit_window
        from fixtures.metadata import start_run

        with db.engine.begin() as conn:
            pipeline = add_pipeline(conn, "DM")
            task = add_task(conn, pipeline, "read")
            run = start_run(conn, pipeline)
            summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
            with selected_project(1):
                window = admit_window(
                    conn,
                    task,
                    summary,
                    datetime.now(UTC),
                    WindowDefinition(
                        StoredOffset(OffsetType.TIMESTAMP, "2000-01-01T00:00:00+00:00"), ("P",)
                    ),
                )
        source_start = as_utc(started.json()["data"]["started_at"])
        assert (
            (window.high > source_start)
            if queries_ended or status == "SUCCESS"
            else (window.high == source_start)
        )


def test_agent_ending_refuses_a_foreign_process_identity(agent_scene):
    db, *_ = agent_scene
    attempt = claim(agent_scene)
    assert (
        post(
            agent_scene,
            "report",
            attempt_id=attempt,
            operation="START",
            pid=123,
            process_start="admitted-birth",
        ).status_code
        == 200
    )
    answer = post(
        agent_scene,
        "report",
        attempt_id=attempt,
        operation="END",
        status="FAILED",
        pid=124,
        process_start="foreign-birth",
        queries_ended=True,
    )
    assert answer.status_code == 403 and "PID/birth" in answer.text
    with db.engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT STATUS AS status FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
                {"id": attempt},
            ).scalar_one()
            == "RUNNING"
        )
        assert (
            conn.execute(
                text("SELECT COUNT(*) AS n FROM AUD_ATTEMPT_END_CHECKS WHERE ATTEMPT_ID=:id"),
                {"id": attempt},
            ).scalar_one()
            == 0
        )


@pytest.mark.parametrize("start_committed", [False, True, None])
def test_start_response_loss_ends_the_claim_and_keeps_observed_identity(
    agent_scene, tmp_path, monkeypatch, start_committed
):
    import sys
    from types import SimpleNamespace

    from etl_craft.core.errors import ServerError
    from etl_craft.execution import query_cancellation
    from etl_craft.execution.processes import ChildSpec, run_child
    from etl_craft.services.operations.agent_models import AgentReply
    from fixtures.agents import agent_loop, running_task

    db, _, headers, _, _, _ = agent_scene
    attempt = claim(agent_scene, "PYTHON")
    task = running_task(tmp_path, attempt, started_reported=False)
    calls = 0

    def exchange(action, request, **_):
        nonlocal calls
        calls += 1
        never = start_committed is None and request.operation == "START"
        if never or (calls == 1 and not start_committed):
            raise ServerError("START response lost; restore the API") from TimeoutError()
        response = post(agent_scene, "report", **encode(request))
        assert response.status_code == 200, response.text
        if calls == 1:
            raise ServerError(
                "START response lost after commit; restore the API"
            ) from TimeoutError()
        return AgentReply(response.json().get("data"))

    client = SimpleNamespace(call=exchange, token=headers["Authorization"].removeprefix("Bearer "))
    agent = agent_loop(client, task)
    outcome = run_child(
        ChildSpec(
            (sys.executable, "-c", "import threading; threading.Event().wait()"),
            timeout_seconds=5,
            log_path=tmp_path / "output",
        ),
        cancel=task.cancel,
        on_started=lambda pid: agent._started(task, pid),
    )
    monkeypatch.setattr(query_cancellation, "confirm_stopped", lambda *_, **__: None)
    if start_committed is None:
        with pytest.raises(ServerError):
            agent._finish(task, outcome)
    assert agent._finish(task, outcome)
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STATUS AS status,PROCESS_ID AS pid,PROCESS_BIRTH AS birth, "
                "ERROR_MESSAGE AS message, FAILURE_CLASS AS failure_class FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).one()
        kinds = (
            conn.execute(
                text(
                    "SELECT CHECKED_PART AS kind FROM AUD_ATTEMPT_END_CHECKS WHERE ATTEMPT_ID=:id"
                ),
                {"id": attempt},
            )
            .scalars()
            .all()
        )
    assert row.status == AttemptStatus.FAILED
    assert row.failure_class == "TRANSIENT"
    started = (None, None) if start_committed is None else (outcome.pid, outcome.process_start)
    assert (row.pid, row.birth) == started
    assert "START" in row.message
    assert set(kinds) == {"PROCESS", "QUERIES"}


def test_an_agent_reads_and_decides_only_the_files_its_named_wait_admitted(agent_scene, tmp_path):
    db, client, headers, _, _owner, _config = agent_scene
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    admitted = str((inbox / "a.csv").resolve())
    stranger = str((inbox / "b.csv").resolve())
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        wait = add_task(conn, pipeline, "wait", "EVENT_WAIT", EVENT_FILE=str(inbox / "*.csv"))
        validate = add_task(
            conn,
            pipeline,
            "validate",
            "FILE_VALIDATION",
            SCRIPT_FILE="validation_scripts/check.py",
            FILE_FORMAT="CSV",
            SOURCE_EVENT="wait",
        )
        run = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        wait_run = transitions.find_or_create_task_run(conn, wait, run).task_run_id
        transitions.finish_task_run(conn, wait_run, status="SUCCESS")
        conn.execute(
            text("INSERT INTO AUD_TASK_EVENTS (TASK_RUN_ID, EVENT_DETAILS) VALUES (:r, '{}')"),
            {"r": wait_run},
        )
        conn.execute(
            text(
                "INSERT INTO AUD_CONSUMED_FILES (TASK_ID, FILE_PATH, TASK_RUN_ID) VALUES (:t,:p,:r)"
            ),
            {"t": wait, "p": admitted, "r": wait_run},
        )
        summary = transitions.find_or_create_task_run(conn, validate, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
    claimed = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["PYTHON", "WAREHOUSE"]},
    )
    assert claimed.status_code == 200 and claimed.json()["data"]["task"]["attempt_id"] == attempt

    def report(operation, **fields):
        body = {"version": __version__, "attempt_id": attempt, "operation": operation} | fields
        return client.post("/api/v1/agent/report", headers=headers, json=body)

    listed = report("EVENT_FILES", wait_code="wait")
    assert listed.status_code == 200, listed.text
    assert [f["path"] for f in listed.json()["data"]] == [admitted]
    assert report("EVENT_FILES", wait_code="validate").status_code != 200  # not the named wait
    digest = {"sha256": "a" * 64, "size_bytes": 3}
    assert (
        report("EVENT_FILE_RESULT", wait_code="wait", file_path=stranger, **digest).status_code
        != 200
    )  # a file this run's wait did not admit
    decided = report("EVENT_FILE_RESULT", wait_code="wait", file_path=admitted, **digest)
    assert decided.status_code == 200, decided.text
    refused = report(
        "EVENT_FILE_RESULT",
        wait_code="wait",
        file_path=admitted,
        error_message="header wrong",
        **digest,
    )
    assert refused.status_code == 200, refused.text
    with db.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT STATUS AS status, REASON AS reason FROM AUD_EVENT_FILE_DECISIONS "
                "ORDER BY EVENT_FILE_DECISION_ID"
            )
        ).all()
    assert [(r.status, r.reason) for r in rows] == [("ACCEPTED", None), ("REFUSED", "header wrong")]


def test_agent_claim_replays_recorded_run_inputs_after_config_changes(agent_scene):
    from etl_craft.services.operations.requests import RunRequest
    from etl_craft.services.operations.run_parameters import admit

    db, client, headers, _, _, config = agent_scene
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "INPUTS")
        task = add_task(conn, pipeline, "load", "PYTHON", INPUT_PARAMS='{"day":1}')
    ctx = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    with selected_project(1):
        _, run, _ = admit(
            ctx,
            RunRequest(
                pipeline_code="INPUTS",
                params=('load.INPUT_PARAMS={"day":2}',),
                request_key="agent-inputs",
            ),
        )
    with db.engine.begin() as conn:
        transitions.admit_run(conn, run, SYSTEM_ACTOR)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
        conn.execute(
            text(
                "UPDATE CFG_TASK_PARAMETERS SET PARAMETER_VALUE='current' "
                "WHERE TASK_ID=:task AND PARAMETER_NAME='INPUT_PARAMS'"
            ),
            {"task": task},
        )
    response = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["PYTHON"]},
    )
    assert response.status_code == 200, response.text
    metadata = response.json()["data"]["task"]
    assert metadata["attempt_id"] == attempt
    assert metadata["task_params"]["INPUT_PARAMS"] == '{"day":2}'


def test_agent_alert_delivery_uses_scoped_attempt_and_server_credentials(agent_scene, monkeypatch):
    from etl_craft.core.enums import RunStatus
    from etl_craft.services.operations import alert_delivery

    db, client, headers, _, _, _ = agent_scene
    monkeypatch.setenv("ALERT_URL", "https://receiver.invalid/private-url-token")
    monkeypatch.setenv("ALERT_KEY", "private-signing-key-" + "x" * 32)
    with db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "ALERTED")
        task = add_task(
            conn,
            pipeline,
            "notify",
            "ALERT",
            ALERT_CHANNEL="ops",
        )
        conn.execute(
            text(
                "INSERT INTO CFG_ALERT_CHANNELS(PROJECT_ID,CHANNEL_NAME,CHANNEL_TYPE,URL_SECRET,"
                "SIGNING_SECRET,DEFAULT_ALERT_ON) VALUES"
                "(1,'ops','WEBHOOK','ALERT_URL','ALERT_KEY','FAILURE')"
            )
        )
        source = transitions.create_run(conn, pipeline, SYSTEM_ACTOR)
        transitions.finalize_pipeline_run(conn, source, RunStatus.FAILED)
    with db.engine.begin() as conn:
        summary = transitions.find_or_create_task_run(conn, task, source).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
    claimed = client.post(
        "/api/v1/agent/claim",
        headers=headers,
        json={"version": __version__, "free_kinds": ["WAREHOUSE"]},
    )
    assert claimed.status_code == 200, claimed.text
    data = claimed.json()["data"]
    assert "secret_values" not in data and "secret_provider" not in data
    credential = {"Authorization": "Bearer " + data["credential"]}
    sent = []
    monkeypatch.setattr(
        alert_delivery, "post", lambda url, body, headers: sent.append(body) or (204, None)
    )
    response = client.post(
        "/api/v1/agent/report",
        headers=credential,
        json={"version": __version__, "attempt_id": attempt, "operation": "ALERT"},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["variables"]["ALERT_SENT"] is True and len(sent) == 1
    assert "private-url-token" not in response.text and "private-signing-key" not in response.text


@pytest.mark.parametrize("scope", ["pipeline", "task"])
def test_agent_claim_observes_pauses_created_after_queueing_without_taking_a_slot(
    agent_scene, scope
):
    db, client, _, human, _, _ = agent_scene
    attempt = queue(db)
    body = {"pipeline_code": "P", "action": "PAUSE", "reason": "maintenance"}
    if scope == "task":
        body.update(task_code="T", outcome="SKIPPED")
    else:
        body.update(active_runs="DRAIN")
    response = client.post("/api/v1/projects/default/controls", json=body, headers=human)
    assert response.status_code == 200, response.text
    assert claim_available(agent_scene) is None
    with db.engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT STATUS AS status,LEASE_OWNER_ID AS owner FROM AUD_TASK_ATTEMPTS "
                "WHERE ATTEMPT_ID=:id"
            ),
            {"id": attempt},
        ).one()
        assert row.owner is None
        assert row.status == (AttemptStatus.CANCELLED if scope == "task" else AttemptStatus.QUEUED)
        if scope == "task":
            assert (
                conn.execute(text("SELECT STATUS AS status FROM AUD_TASK_RUNS")).scalar_one()
                == "SKIPPED"
            )
            assert (
                conn.execute(
                    text(
                        "SELECT count(*) AS count FROM AUD_RUN_INTERVENTIONS "
                        "WHERE ACTION='PAUSE_APPLIED'"
                    )
                ).scalar_one()
                == 1
            )


def test_agents_name_running_attempts_only_for_readers_who_see_their_pipeline(agent_scene):
    db, client, _, human, agent_id, config = agent_scene
    attempt = claim(agent_scene)
    assert post(agent_scene, "report", attempt_id=attempt, operation="START", pid=123).status_code
    sampled = AttemptSample(attempt, 123, 220 * 1024 * 1024, 0.5)
    stranger = AttemptSample(attempt + 1, 77, 1, None)
    measured = encode(replace(resources(), samples=(sampled, stranger)))
    answer = post(agent_scene, "renew", attempts=[attempt], status="ACTIVE", resources=measured)
    assert answer.status_code == 200, answer.text

    def running(headers):
        body = client.get("/api/v1/agents", headers=headers).json()
        assert body["deployment"] == "CONTROLLER_AGENTS"
        agent = next(a for a in body["agents"] if a["agent_id"] == agent_id)
        return agent["running"]

    [shown] = running(human)
    assert shown["pipeline_code"] == "P" and shown["task_code"] == "T"
    assert shown["project_code"] == "default" and shown["attempt_number"] == 1
    assert (shown["pid"], shown["rss_bytes"], shown["cpu_cores"]) == (123, 220 * 1024 * 1024, 0.5)
    assert shown["sampled"] is True
    ctx = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    viewer = invoke(ctx, ActionName.TOKEN_CREATE, TokenCreate(name="reader", role=ApiRole.VIEWER))
    with db.engine.begin() as conn:
        conn.execute(text("UPDATE CFG_ACCESS_GRANTS SET ACTIVE_FLAG='N'"))
    [hidden] = running({"Authorization": f"Bearer {viewer.token}"})
    assert hidden["attempt_id"] == attempt
    assert {
        hidden[k] for k in ("project_code", "pipeline_code", "pipeline_run_id", "task_code")
    } == {None}
    # A sample for another process is not this attempt's; an unsampled platform says so.
    moved = encode(replace(resources(), samples=(replace(sampled, pid=999),)))
    assert post(agent_scene, "renew", attempts=[attempt], status="ACTIVE", resources=moved)
    [unmatched] = running(human)
    assert unmatched["sampled"] is True and unmatched["rss_bytes"] is None
    unsampled = encode(resources())
    assert post(agent_scene, "renew", attempts=[attempt], status="ACTIVE", resources=unsampled)
    assert running(human)[0]["sampled"] is False
    negative = encode(replace(resources(), samples=(replace(sampled, rss_bytes=-1),)))
    refused = post(agent_scene, "renew", attempts=[attempt], status="ACTIVE", resources=negative)
    assert refused.status_code == 400 and "nonnegative child memory" in refused.text


def test_a_handed_off_trigger_whose_agent_died_is_recovered_after_attested_reconcile(
    agent_scene,
):
    """The agent dies after the handoff and before its exit report; reconcile records the exit."""
    from etl_craft.core.actor import Actor, ActorKind
    from etl_craft.core.enums import ActionOutcome, RunStatus
    from etl_craft.core.errors import ExitCode
    from etl_craft.execution.trigger_waits import check_trigger_waits
    from etl_craft.services.operations.requests import ReconcileInput
    from fixtures.auth import service_token
    from fixtures.cancellation import wait_for

    db, client, _, human, agent_id, config = agent_scene
    service_token(db.engine, "trigger-owner")
    actor = Actor("trigger-owner", ActorKind.SERVICE)
    with db.engine.begin() as conn:
        parent = add_pipeline(conn, "PARENT")
        add_pipeline(conn, "CHILD")
        task = add_task(conn, parent, "trigger", "RUN_PIPELINE", TRIGGER_PIPELINE_CODE="CHILD")
        run = transitions.create_run(conn, parent, actor)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt_id = transitions.queue_attempt(conn, summary, actor)
    assert claim_available(agent_scene).data["task"]["attempt_id"] == attempt_id
    # The lease the agent last renewed is the one the handoff keeps; it has since run out.
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:soon WHERE ATTEMPT_ID=:id"),
            {"soon": datetime.now(UTC) + timedelta(seconds=2), "id": attempt_id},
        )
    started = post(
        agent_scene,
        "report",
        attempt_id=attempt_id,
        operation="START",
        pid=123,
        process_start="killed-trigger-birth",
    )
    assert started.status_code == 200 and started.json()["data"]["trigger"]
    # kill -9 of the agent: no END report, and its registration is gone.
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE SYS_AGENTS SET STATUS='GONE' WHERE AGENT_ID=:id"), {"id": agent_id}
        )
        child = conn.execute(
            text(
                "SELECT PIPELINE_RUN_ID AS run_id FROM AUD_PIPELINE_RUNS "
                "WHERE TRIGGERED_BY_TASK_RUN_ID=:summary"
            ),
            {"summary": summary},
        ).scalar_one()
        transitions.admit_run(conn, child, actor)
        assert transitions.finalize_pipeline_run(conn, child, RunStatus.SUCCESS).ended
    check_trigger_waits(db.engine, run, datetime.now(UTC))
    with db.engine.begin() as conn:
        assert transitions.finalize_pipeline_run(conn, run, RunStatus.FAILED).ended

    path = "/api/v1/projects/default/controls"
    body = {
        "pipeline_code": "PARENT",
        "run_id": run,
        "action": "RECOVER",
        "reason": "resume the parent run",
    }
    refused = client.post(path, headers=human, json=body)
    assert refused.status_code == 409, refused.text
    assert refused.json()["error"] == "RunRefusedError"
    assert refused.json()["exit_code"] == ExitCode.RUN_REFUSED
    message = refused.json()["message"]
    assert f"run_id={run}" in message
    assert "PARENT.trigger" in message
    assert f"attempt_id={attempt_id}" in message
    assert "requires ended ownership and process/query evidence" in message
    assert "missing exit evidence" in message
    assert (
        "etl-craft --project default reconcile --pipeline-code PARENT --task-code trigger "
        "--attest-ended --reason REASON"
    ) in message
    audit = client.get("/api/v1/projects/default/audit", headers=human).json()["actions"]
    assert any(
        item["command"] == ActionName.CONTROL and item["outcome"] == ActionOutcome.FAILURE
        for item in audit
    )
    with db.engine.connect() as conn:
        assert not conn.execute(text("SELECT CONTROL_ID AS id FROM AUD_CONTROL_REQUESTS")).first()

    def expired():
        with db.engine.connect() as conn:
            return conn.execute(
                text(
                    "SELECT LEASE_EXPIRES_AT < CURRENT_TIMESTAMP AS expired "
                    "FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"
                ),
                {"id": attempt_id},
            ).scalar_one()

    wait_for(expired)
    operator = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    result = invoke(
        operator,
        ActionName.RECONCILE,
        ReconcileInput(
            pipeline_code="PARENT",
            task_code="trigger",
            attest_ended=True,
            reason="agent pod killed after the handoff",
        ),
    )

    assert "1 ending evidence" in result.message
    with db.engine.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT a.STATUS AS status, e.CHECKED_PART AS kind, e.CONFIRMATION_TYPE AS "
                "evidence, "
                "e.REASON AS reason FROM AUD_TASK_ATTEMPTS a JOIN AUD_ATTEMPT_END_CHECKS e "
                "ON e.ATTEMPT_ID=a.ATTEMPT_ID WHERE a.ATTEMPT_ID=:id"
            ),
            {"id": attempt_id},
        ).all()
        assert {row.kind for row in rows} == {"PROCESS", "QUERIES"}
        assert {row.status for row in rows} == {"HANDED_OFF"}
        assert {row.reason for row in rows} == {"agent pod killed after the handoff"}
        assert "ATTESTED" in {row.evidence for row in rows}

    recovered = client.post(path, headers=human, json={**body, "dry_run": True})
    assert recovered.status_code == 200, recovered.text


@pytest.mark.parametrize("paused", ["PARENT", "CHILD"])
def test_a_drain_finishes_an_in_flight_trigger_and_a_paused_child_fails_it_at_once(
    agent_scene, paused
):
    """DRAIN on the parent lets a running trigger admit its child; a paused child refuses it."""
    from etl_craft.core.actor import Actor, ActorKind
    from fixtures.auth import service_token

    db, client, _, human, _, _ = agent_scene
    service_token(db.engine, "trigger-owner")
    actor = Actor("trigger-owner", ActorKind.SERVICE)
    with db.engine.begin() as conn:
        parent = add_pipeline(conn, "PARENT")
        add_pipeline(conn, "CHILD")
        task = add_task(conn, parent, "trigger", "RUN_PIPELINE", TRIGGER_PIPELINE_CODE="CHILD")
        run = transitions.create_run(conn, parent, actor)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt_id = transitions.queue_attempt(conn, summary, actor)
    assert claim_available(agent_scene).data["task"]["attempt_id"] == attempt_id
    body = {"pipeline_code": paused, "action": "PAUSE", "active_runs": "DRAIN", "reason": "hold"}
    response = client.post("/api/v1/projects/default/controls", json=body, headers=human)
    assert response.status_code == 200, response.text

    started = post(
        agent_scene,
        "report",
        attempt_id=attempt_id,
        operation="START",
        pid=321,
        process_start="drain-trigger-birth",
    )

    with db.engine.connect() as conn:
        children = (
            conn.execute(
                text(
                    "SELECT PIPELINE_RUN_ID AS run_id FROM AUD_PIPELINE_RUNS "
                    "WHERE TRIGGERED_BY_TASK_RUN_ID=:summary"
                ),
                {"summary": summary},
            )
            .scalars()
            .all()
        )
    if paused == "PARENT":
        assert started.status_code == 200, started.text
        assert started.json()["data"]["trigger"] and len(children) == 1
        return
    assert started.status_code >= 400 and children == []
    message = started.text
    assert f"trigger PARENT run {run}: child pipeline CHILD is paused (DRAIN)" in message
    assert f"resume CHILD, then recover run {run}" in message


@pytest.mark.parametrize("mode,ending", [("WAIT", "HANDED_OFF"), ("DETACH", "SUCCESS")])
def test_trigger_owner_can_report_physical_exit_after_admitting_child(agent_scene, mode, ending):
    from etl_craft.core.actor import Actor, ActorKind
    from etl_craft.core.enums import ControlAction, RunStatus
    from etl_craft.engine import runlog
    from etl_craft.execution.trigger_waits import check_trigger_waits
    from etl_craft.services.operations.recovery import check_recovery
    from fixtures.auth import service_token

    db, _, _, _, _, _ = agent_scene
    service_token(db.engine, "trigger-owner")
    actor = Actor("trigger-owner", ActorKind.SERVICE)
    with db.engine.begin() as conn:
        parent = add_pipeline(conn, "PARENT")
        add_pipeline(conn, "CHILD")
        task = add_task(
            conn,
            parent,
            "trigger",
            "RUN_PIPELINE",
            TRIGGER_PIPELINE_CODE="CHILD",
            TRIGGER_MODE=mode,
        )
        run = transitions.create_run(conn, parent, actor)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt_id = transitions.queue_attempt(conn, summary, actor)
    assert claim_available(agent_scene).data["task"]["attempt_id"] == attempt_id
    started = post(
        agent_scene,
        "report",
        attempt_id=attempt_id,
        operation="START",
        pid=123,
        process_start="test-trigger-birth",
    )
    assert started.status_code == 200 and started.json()["data"]["trigger"]
    evidence = {
        "attempt_id": attempt_id,
        "operation": "END",
        "status": "SUCCESS",
        "pid": 123,
        "process_start": "test-trigger-birth",
        "queries_ended": True,
    }
    mismatched = post(agent_scene, "report", **(evidence | {"pid": 124}))
    assert mismatched.status_code >= 400
    for _ in range(2):
        response = post(agent_scene, "report", **evidence)
        assert response.status_code == 200, response.text
    with db.engine.connect() as conn:
        status = conn.execute(
            text("SELECT STATUS AS status FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:attempt_id"),
            {"attempt_id": attempt_id},
        ).scalar_one()
        acknowledgements = (
            conn.execute(
                text(
                    "SELECT CHECKED_PART AS kind FROM AUD_ATTEMPT_END_CHECKS WHERE "
                    "ATTEMPT_ID=:attempt_id"
                ),
                {"attempt_id": attempt_id},
            )
            .scalars()
            .all()
        )
    assert status == ending
    assert set(acknowledgements) == {"PROCESS", "QUERIES"}

    with db.engine.begin() as conn:
        child = conn.execute(
            text(
                "SELECT PIPELINE_RUN_ID AS run_id FROM AUD_PIPELINE_RUNS "
                "WHERE TRIGGERED_BY_TASK_RUN_ID=:summary"
            ),
            {"summary": summary},
        ).scalar_one()
        transitions.admit_run(conn, child, actor)
        assert transitions.finalize_pipeline_run(conn, child, RunStatus.SUCCESS).ended
    check_trigger_waits(db.engine, run, datetime.now(UTC))
    with db.engine.begin() as conn:
        assert transitions.finalize_pipeline_run(conn, run, RunStatus.FAILED).ended
        selected = runlog.select_run(conn, parent, runlog.RunSelector(run_id=run))
        check_recovery(conn, selected, ControlAction.RECOVER, None, project="default")


@pytest.fixture
def claimed_trigger(agent_scene):
    """A trigger's attempt that the agent has claimed, and a way to read how it stands."""
    from etl_craft.core.actor import Actor, ActorKind
    from fixtures.auth import service_token

    db = agent_scene[0]
    service_token(db.engine, "trigger-owner")
    actor = Actor("trigger-owner", ActorKind.SERVICE)
    with db.engine.begin() as conn:
        parent = add_pipeline(conn, "PARENT")
        add_pipeline(conn, "CHILD")
        task = add_task(conn, parent, "trigger", "RUN_PIPELINE", TRIGGER_PIPELINE_CODE="CHILD")
        run = transitions.create_run(conn, parent, actor)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt_id = transitions.queue_attempt(conn, summary, actor)
    assert claim_available(agent_scene).data["task"]["attempt_id"] == attempt_id

    def state():
        with db.engine.connect() as conn:
            status = conn.execute(
                text("SELECT STATUS AS status FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:id"),
                {"id": attempt_id},
            ).scalar_one()
            evidence = conn.execute(
                text(
                    "SELECT CHECKED_PART AS kind FROM AUD_ATTEMPT_END_CHECKS WHERE ATTEMPT_ID=:id"
                ),
                {"id": attempt_id},
            ).scalars()
            return status, set(evidence)

    process = {"attempt_id": attempt_id, "pid": 321, "process_start": "birth"}
    return process, state


@pytest.mark.parametrize(
    ("start_arrived", "status"),
    [
        pytest.param(False, "FAILED", id="its start report never arrived"),
        pytest.param(True, "HANDED_OFF", id="only the answer got lost"),
    ],
)
def test_a_trigger_that_never_heard_of_its_start_ends_with_evidence_of_its_exit(
    agent_scene, claimed_trigger, start_arrived, status
):
    process, state = claimed_trigger
    if start_arrived:
        assert post(agent_scene, "report", operation="START", **process).status_code == 200
    ending = {"operation": "END", "status": "FAILED", "error_message": "no answer within 35 s"}
    response = post(agent_scene, "report", queries_ended=True, **process, **ending)
    assert response.status_code == 200, response.text
    assert state() == (status, {"PROCESS", "QUERIES"})


@pytest.mark.parametrize("reached", ["its start arrived", "its process ran", "it never ran"])
def test_a_fenced_triggers_exit_is_recorded_however_far_it_got(
    agent_scene, claimed_trigger, reached
):
    db, _, _, _, owner, _ = agent_scene
    process, state = claimed_trigger
    if reached == "it never ran":
        process |= {"pid": None, "process_start": None}
    if reached == "its start arrived":
        assert post(agent_scene, "report", operation="START", **process).status_code == 200
    else:
        attempt = process["attempt_id"]
        with db.engine.begin() as conn:
            conn.execute(
                text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past WHERE ATTEMPT_ID=:id"),
                {"past": datetime.now(UTC) - timedelta(seconds=1), "id": attempt},
            )
            transitions.lose_attempt(conn, attempt, SYSTEM_ACTOR, owner=str(owner))
    response = post(agent_scene, "report", operation="EXITED", queries_ended=True, **process)
    assert response.status_code == 200, response.text
    status = "HANDED_OFF" if reached == "its start arrived" else "LOST"
    assert state() == (status, {"PROCESS", "QUERIES"})


def test_a_stop_of_a_task_whose_process_never_started_completes(agent_scene):
    """Its agent stopped it while it still waited for the process that had its slot before."""
    from etl_craft.core.enums import ControlAction, ControlStatus
    from etl_craft.engine import controls
    from etl_craft.execution.control_flow import advance
    from etl_craft.services.operations.requests import ControlRequest

    db, _, _, _, _, config = agent_scene
    attempt = claim(agent_scene)
    stop = invoke(
        OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN),
        ActionName.CONTROL,
        ControlRequest(pipeline_code="P", action=ControlAction.ABORT, reason="cancel owned work"),
    )
    ending = {"operation": "END", "status": "CANCELLED", "queries_ended": True}
    response = post(agent_scene, "report", attempt_id=attempt, **ending)
    assert response.status_code == 200, response.text
    advance(db.engine, stop.pipeline_run_id, observed=True)
    with db.engine.connect() as conn:
        assert controls.get(conn, stop.control_id).status == ControlStatus.COMPLETED


def test_a_trigger_start_sent_twice_admits_one_child(agent_scene):
    """A START retried after a lost answer finds the recorded start and the existing child."""
    from etl_craft.core.actor import Actor, ActorKind
    from fixtures.auth import service_token

    db, _, _, _, _, _ = agent_scene
    service_token(db.engine, "trigger-owner")
    actor = Actor("trigger-owner", ActorKind.SERVICE)
    with db.engine.begin() as conn:
        parent = add_pipeline(conn, "PARENT")
        add_pipeline(conn, "CHILD")
        task = add_task(conn, parent, "trigger", "RUN_PIPELINE", TRIGGER_PIPELINE_CODE="CHILD")
        run = transitions.create_run(conn, parent, actor)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt_id = transitions.queue_attempt(conn, summary, actor)
    assert claim_available(agent_scene).data["task"]["attempt_id"] == attempt_id
    start = {"attempt_id": attempt_id, "operation": "START", "pid": 321, "process_start": "birth"}
    for _ in range(2):
        started = post(agent_scene, "report", **start)
        assert started.status_code == 200, started.text
        assert started.json()["data"]["trigger"]
    with db.engine.connect() as conn:
        children = conn.execute(
            text(
                "SELECT COUNT(*) AS children FROM AUD_PIPELINE_RUNS "
                "WHERE TRIGGERED_BY_TASK_RUN_ID=:summary"
            ),
            {"summary": summary},
        ).scalar_one()
    assert children == 1


def test_a_cancel_report_sent_twice_is_accepted_both_times(agent_scene):
    """A CANCEL retried after a lost answer finds the same pending control."""
    from etl_craft.core.enums import ControlAction
    from etl_craft.services.operations.requests import ControlRequest

    db, client, headers, _, _, config = agent_scene
    attempt = claim(agent_scene)
    started = post(
        agent_scene, "report", attempt_id=attempt, operation="START", pid=123, process_start="b"
    )
    assert started.status_code == 200, started.text
    ctx = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)
    invoke(
        ctx,
        ActionName.CONTROL,
        ControlRequest(pipeline_code="P", action=ControlAction.ABORT, reason="cancel owned work"),
    )
    body = {
        "version": __version__,
        "attempt_id": attempt,
        "operation": "CANCEL",
        "pid": 123,
        "process_start": "b",
        "queries_ended": True,
    }
    for _ in range(2):
        response = client.post("/api/v1/agent/report", headers=headers, json=body)
        assert response.status_code == 200, response.text


def test_a_fenced_process_exit_is_recorded_once_its_claim_is_lost(agent_scene):
    """The agent reports its fenced child's exit; it waits for the loss, then is recorded once."""
    db, _, _, _, owner, _ = agent_scene
    attempt = claim(agent_scene)
    started = post(
        agent_scene, "report", attempt_id=attempt, operation="START", pid=123, process_start="b"
    )
    assert started.status_code == 200, started.text
    exited = {"attempt_id": attempt, "operation": "EXITED", "pid": 123, "process_start": "b"}

    def acknowledgements():
        with db.engine.connect() as conn:
            return set(
                conn.execute(
                    text(
                        "SELECT CHECKED_PART AS kind FROM AUD_ATTEMPT_END_CHECKS WHERE "
                        "ATTEMPT_ID=:id"
                    ),
                    {"id": attempt},
                ).scalars()
            )

    pending = post(agent_scene, "report", **exited, queries_ended=True)
    assert pending.status_code == 200 and pending.json()["data"] == {"pending": True}
    assert acknowledgements() == set()
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET LEASE_EXPIRES_AT=:past WHERE ATTEMPT_ID=:id"),
            {"past": datetime.now(UTC) - timedelta(seconds=1), "id": attempt},
        )
        transitions.lose_attempt(conn, attempt, SYSTEM_ACTOR, owner=str(owner))
    other = post(agent_scene, "report", **(exited | {"pid": 456}), queries_ended=True)
    assert other.status_code == 403 and "recorded PID/birth" in other.text
    assert acknowledgements() == set()
    for _ in range(2):
        recorded = post(agent_scene, "report", **exited, queries_ended=True)
        assert recorded.status_code == 200, recorded.text
    assert acknowledgements() == {"PROCESS", "QUERIES"}


def test_agent_child_and_end_report_record_load_rule_counts_once_and_validate(
    agent_scene, tmp_path, monkeypatch
):
    """Agent child and END reports persist load_rule_counts once and validate inputs."""
    import contextlib
    import json
    import os
    import sys
    from pathlib import Path

    import yaml

    from etl_craft.agent import child as agent_child
    from etl_craft.core.enums import AgentReport
    from etl_craft.execution.leases import process_start
    from etl_craft.services.operations.agent_models import AgentReply, AgentTask
    from etl_craft.services.operations.requests import RunFilter, TaskSelection
    from etl_craft.services.operations.serialization import from_json
    from etl_craft.warehouse.connection import build_warehouse_engine

    db, client, headers, _, owner, config = agent_scene
    config_file = config.config_path
    config_file.parent.mkdir(parents=True, exist_ok=True)
    (config_file.parent / "sql_scripts").mkdir(exist_ok=True)
    eng = config.engine
    eng_block: dict[str, object] = {
        "Jdbc_url": eng.jdbc_url,
        "Auth_mode": eng.auth_mode,
    }
    if eng.user:
        eng_block["User"] = eng.user
    if eng.schema:
        eng_block["Schema"] = eng.schema
    if "secret_var" in eng.extra:
        eng_block["Secret"] = eng.extra["secret_var"]
    config_file.write_text(
        yaml.safe_dump(
            {
                "Secrets": {"Source_type": "ENVIRONMENT"},
                "Orchestration": {"Project": "default"},
                "Deployment": {"Topology": "CONTROLLER_AGENTS"},
                "Engine": {"dev": eng_block},
                "Warehouse": {
                    "dev": {
                        "Jdbc_url": config.warehouse.jdbc_url,
                        "Auth_mode": "NONE",
                        "Schema": "main",
                    }
                },
                "Privacy": {"Hmac_secret": "ETL_CRAFT_TEST_PRIVACY_SECRET"},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    from etl_craft.core.errors import SqlGuardError

    agent_config_file = tmp_path / "agent" / "craft-connector.yml"
    agent_config_file.parent.mkdir(parents=True, exist_ok=True)
    agent_config_file.write_text(
        yaml.safe_dump(
            {
                "Secrets": {"Source_type": "ENVIRONMENT"},
                "Deployment": {"Topology": "CONTROLLER_AGENTS"},
                "Warehouse": {
                    "dev": {
                        "Jdbc_url": config.warehouse.jdbc_url,
                        "Auth_mode": "NONE",
                        "Schema": "main",
                    }
                },
                "Privacy": {"Hmac_secret": "ETL_CRAFT_TEST_PRIVACY_SECRET"},
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    wh = build_warehouse_engine(config)
    try:
        with wh.begin() as wconn:
            wconn.execute(
                text(
                    "CREATE TABLE main.agent_lr ("
                    "id BIGINT, d DATE, EC_ROW_ID BIGINT, EC_PIPELINE_RUN_ID BIGINT, "
                    "EC_PIPELINE_ID BIGINT, EC_TASK_RUN_ID BIGINT, EC_UPDATED_AT TIMESTAMP)"
                )
            )
    finally:
        wh.dispose()

    class _HttpAgentClient:
        def __init__(self, api_url, *, token, deadline=None):
            self._headers = {"Authorization": f"Bearer {token}"}

        def call(self, action, request, timeout=None):
            resp = client.post("/api/v1/agent/report", headers=self._headers, json=encode(request))
            assert resp.status_code == 200, resp.text
            return AgentReply(resp.json()["data"])

    monkeypatch.setattr(agent_child, "AgentClient", _HttpAgentClient)
    monkeypatch.setattr(agent_child, "_watch_attempt", lambda folder, parent, birth: None)
    monkeypatch.setattr(agent_child, "_load_bundle", lambda store, cfg, bid: config)
    ctx = OperationContext(db.engine, config, SYSTEM_ACTOR, role=ApiRole.ADMIN)

    def _setup_and_run_child(pipeline_code: str, row_limit: str) -> tuple[int, int, dict]:
        with db.engine.begin() as conn:
            pid = add_pipeline(conn, pipeline_code)
            add_source_column(conn, "w.main.agent_lr", "id", "BIGINT", 1)
            add_source_column(conn, "w.main.agent_lr", "d", "DATE", 2)
            tid = add_task(
                conn,
                pid,
                "load",
                "SQL",
                SQL_ACTION="OVERWRITE_TABLE",
                TARGET_OBJECT="main.agent_lr",
                SELECT_QUERY=(
                    "SELECT CAST(1 AS BIGINT) AS id, '2026-06-05' AS d "
                    "UNION ALL SELECT 2, 'not-a-date'"
                ),
            )
            conn.execute(
                text(
                    "INSERT INTO CFG_LOAD_RULES "
                    "(PIPELINE_ID, TASK_ID, COLUMN_NAME, PROBLEM, ACTION, ROW_LIMIT, ACTIVE_FLAG) "
                    "VALUES (:p, :t, 'd', 'BAD_DATE', 'REJECT', :lim, 'Y')"
                ),
                {"p": pid, "t": tid, "lim": row_limit},
            )
            run_id = transitions.create_run(conn, pid, SYSTEM_ACTOR)
            tr_id = transitions.find_or_create_task_run(conn, tid, run_id).task_run_id
            att_id = transitions.queue_attempt(conn, tr_id, SYSTEM_ACTOR)
        claimed = client.post(
            "/api/v1/agent/claim",
            headers=headers,
            json={"version": __version__, "free_kinds": ["WAREHOUSE"]},
        )
        assert claimed.status_code == 200, claimed.text
        lease = claimed.json()["data"]
        lease["task"]["bundle_id"] = "test-bundle"
        started = post(
            agent_scene, "report", attempt_id=att_id, operation="START", pid=4321, process_start="b"
        )
        assert started.status_code == 200, started.text
        work_dir = tmp_path / f"work_{att_id}"
        work_dir.mkdir()
        (work_dir / "lease").write_text(str(1e12), encoding="utf-8")
        (work_dir / "started").write_text(json.dumps(started.json()["data"]), encoding="utf-8")
        work_file = work_dir / "work.json"
        work_file.write_text(
            json.dumps(
                {
                    "parent": os.getpid(),
                    "birth": process_start(os.getpid()) or "b",
                    "profiles": {},
                    "task": lease["task"],
                    "credential": lease["credential"],
                    "holder_id": lease["holder_id"],
                }
            ),
            encoding="utf-8",
        )
        cwd = Path.cwd()
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "agent-child",
                "--config",
                str(agent_config_file),
                "--api",
                "http://testserver",
                "--attempt-id",
                str(att_id),
                "--owner-id",
                str(owner),
                "--work-file",
                str(work_file),
            ],
        )
        try:
            with contextlib.suppress(SqlGuardError):
                agent_child._run()
        finally:
            os.chdir(cwd)
        raw_result = json.loads((work_dir / "result").read_text(encoding="utf-8"))
        return run_id, att_id, raw_result

    # 1. Success with rejects + repeated END report (keyed) records once and shows in status/explain
    run_ok, att_ok, raw_ok = _setup_and_run_child("P_LR_OK", "5")
    ending_ok = replace(
        from_json(AgentTask, raw_ok),
        operation=AgentReport.END,
        request_key=f"end-{att_ok}",
        pid=4321,
        process_start="b",
        queries_ended=True,
    )
    for _ in range(2):
        r = client.post("/api/v1/agent/report", headers=headers, json=encode(ending_ok))
        assert r.status_code == 200, r.text
    with selected_project(1):
        st_ok = invoke(ctx, ActionName.STATUS, RunFilter(pipeline_code="P_LR_OK", run_id=run_ok))
        ex_ok = invoke(
            ctx,
            ActionName.EXPLAIN,
            TaskSelection(pipeline_code="P_LR_OK", task_code="load", run_id=run_ok),
        )
    assert [
        (c.column_name, c.problem.value, c.action.value, c.row_count)
        for c in ex_ok.task.load_rule_counts
    ] == [("d", "BAD_DATE", "REJECT", 1)]
    assert len(st_ok.tasks[0].explanation.task.load_rule_counts) == 1

    # 2. Failure over a limit + repeated unkeyed END report records once and shows in explain
    run_fail, att_fail, raw_fail = _setup_and_run_child("P_LR_FAIL", "0")
    ending_fail = replace(
        from_json(AgentTask, raw_fail),
        operation=AgentReport.END,
        request_key=None,
        pid=4321,
        process_start="b",
        queries_ended=True,
    )
    assert ending_fail.status == AttemptStatus.FAILED
    for _ in range(2):
        r = client.post("/api/v1/agent/report", headers=headers, json=encode(ending_fail))
        assert r.status_code == 200, r.text
    with db.engine.connect() as conn:
        n_rows = conn.execute(
            text("SELECT COUNT(*) FROM AUD_LOAD_RULE_COUNTS WHERE ATTEMPT_ID=:a"),
            {"a": att_fail},
        ).scalar_one()
    assert n_rows == 1
    with selected_project(1):
        ex_fail = invoke(
            ctx,
            ActionName.EXPLAIN,
            TaskSelection(pipeline_code="P_LR_FAIL", task_code="load", run_id=run_fail),
        )
    assert [
        (c.column_name, c.problem.value, c.action.value, c.row_count)
        for c in ex_fail.task.load_rule_counts
    ] == [("d", "BAD_DATE", "REJECT", 1)]

    # 3. Report without load_rule_counts field means no counts; malformed payloads are refused
    att_plain = claim(agent_scene)
    assert (
        post(agent_scene, "report", attempt_id=att_plain, operation="START", pid=99).status_code
        == 200
    )
    for bad_item in (
        {"column_name": "d", "problem": "NOT_A_PROBLEM", "action": "REJECT", "row_count": 1},
        {"column_name": "d", "problem": "BAD_NUMBER", "action": "TRIM", "row_count": 1},
        {"column_name": "d", "problem": "BAD_DATE", "action": "REJECT", "row_count": -1},
        {"column_name": "d", "problem": "BAD_DATE", "action": "REJECT", "row_count": 0},
        {"column_name": "d", "problem": "BAD_DATE", "action": "REJECT", "row_count": True},
    ):
        bad_resp = client.post(
            "/api/v1/agent/report",
            headers=headers,
            json={
                "version": __version__,
                "attempt_id": att_plain,
                "operation": "END",
                "status": "SUCCESS",
                "load_rule_counts": [bad_item],
            },
        )
        assert bad_resp.status_code == 400, bad_resp.text
    ok_plain = client.post(
        "/api/v1/agent/report",
        headers=headers,
        json={
            "version": __version__,
            "attempt_id": att_plain,
            "operation": "END",
            "status": "SUCCESS",
        },
    )
    assert ok_plain.status_code == 200, ok_plain.text
    with db.engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT COUNT(*) FROM AUD_LOAD_RULE_COUNTS WHERE ATTEMPT_ID=:a"),
                {"a": att_plain},
            ).scalar_one()
            == 0
        )
