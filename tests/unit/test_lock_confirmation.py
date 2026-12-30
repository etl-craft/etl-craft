"""A stale lock passes only once its holder is confirmed stopped, where a warehouse can do it."""

from types import SimpleNamespace

import pytest

from etl_craft.agent.task_store import RemoteTaskStore
from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.enums import AgentReport
from etl_craft.core.errors import LockTimeoutError
from etl_craft.dialects.warehouse import registry
from etl_craft.engine.resource_locks import attempt_scope, session_tag
from etl_craft.warehouse import fencing

pytestmark = pytest.mark.unit


class Client:
    """An API that reports a stale holder until the agent confirms it."""

    def __init__(self):
        self.requests = []
        self.token = "agent-a"

    def call(self, action, request, timeout=None):
        self.requests.append(request)
        if request.operation == AgentReport.UNLOCK:
            return SimpleNamespace(data=None)
        if request.confirmed_holder == "attempt:7":
            return SimpleNamespace(data={"acquired": True, "stale_holder": None})
        return SimpleNamespace(data={"acquired": False, "stale_holder": "attempt:7"})


def locks(client):
    return [r.confirmed_holder for r in client.requests if r.operation == AgentReport.LOCK]


def test_an_agent_confirms_a_stale_holder_before_taking_its_lock():
    client, confirmed = Client(), []
    with RemoteTaskStore(client, 9, confirmed.append, "attempt:9:parent").hold(5, "s.target", 30):
        assert confirmed == ["attempt:7"]
    assert locks(client) == [None, "attempt:7"]


def test_an_unconfirmed_stop_keeps_the_agent_out_of_the_lock():
    client = Client()

    def refuse(holder_id):
        raise LockTimeoutError("2 warehouse statement(s) still run")

    store = RemoteTaskStore(client, 9, refuse, "attempt:9:parent")
    with (
        pytest.raises(LockTimeoutError, match=r"s\.target: the lock stays with attempt:7"),
        store.hold(5, "s.target", 30),
    ):
        pytest.fail("the agent wrote while the stale holder's statements still ran")
    assert locks(client) == [None]


@pytest.mark.parametrize("dialect", registry.all_dialects(), ids=lambda d: d.spec.key)
def test_cluster_execution_needs_a_warehouse_that_can_stop_old_statements(dialect, monkeypatch):
    monkeypatch.setattr(fencing, "warehouse_dialect", lambda config: dialect)
    problem = fencing.cluster_problem(SimpleNamespace(warehouse=object()))
    if dialect.session_fencing:
        assert problem is None
    else:
        assert problem is not None
        assert dialect.spec.display_name in problem
        assert "use local execution" in problem


def test_postgres_session_tag_limit_counts_bytes_and_accepts_the_boundary():
    from etl_craft.core.errors import SqlGuardError
    from etl_craft.dialects.warehouse.postgres import PostgresWarehouse

    dialect = PostgresWarehouse()
    tag = "é" * 31 + "x"
    assert len(tag.encode()) == 63
    assert dialect.session_tag_args(tag) == {"application_name": tag}
    with pytest.raises(SqlGuardError, match="63-byte limit"):
        dialect.session_tag_args("é" * 32)


def test_trino_refuses_a_query_id_containing_sql_before_calling_kill_query():
    from etl_craft.core.errors import SqlGuardError
    from etl_craft.dialects.warehouse.trino_iceberg import TrinoIcebergWarehouse

    calls = []

    def execute(statement, parameters=None):
        calls.append(str(statement))
        return SimpleNamespace(all=lambda: [SimpleNamespace(query_id="q'; DROP TABLE target;--")])

    with pytest.raises(SqlGuardError, match="unexpected query id"):
        TrinoIcebergWarehouse().stop_tagged(SimpleNamespace(execute=execute), "etl-craft/attempt:1")
    assert len(calls) == 1
    assert "kill_query" not in calls[0]


@pytest.mark.parametrize("confirmable", [True, False])
def test_failed_agent_warehouse_work_confirms_before_unlocking(confirmable):
    client, confirmed = Client(), []

    def confirm(holder):
        assert not any(r.operation == AgentReport.UNLOCK for r in client.requests)
        confirmed.append(holder)
        if holder != "attempt:7" and not confirmable:
            raise LockTimeoutError("warehouse still running")

    store = RemoteTaskStore(client, 9, confirm, "attempt:9:parent")
    expected = ConnectionError if confirmable else LockTimeoutError
    with pytest.raises(expected), store.hold(5, "s.target", 30):
        raise ConnectionError("warehouse connection dropped")
    assert len(confirmed) == 2
    assert confirmed[0] == "attempt:7"
    assert confirmed[1].startswith("attempt:9:")
    assert any(r.operation == AgentReport.UNLOCK for r in client.requests) == confirmable


def test_local_attempt_tags_are_distinct_between_deployments():
    tags = []
    with acting_as(SYSTEM_ACTOR):
        for owner in ("controller-one", "controller-two"):
            with attempt_scope(7, owner):
                tags.append(session_tag("unused"))
    assert tags[0] != tags[1]


def test_agent_attempt_tags_are_distinct_between_deployments():
    from etl_craft.core.ownership import attempt_holder

    tags = [
        RemoteTaskStore(
            SimpleNamespace(token="attempt-secret"),
            7,
            lambda holder: None,
            attempt_holder(7, token),
        ).session_tag
        for token in ("agent-one", "agent-two")
    ]
    assert tags[0] != tags[1]
    assert all(len(tag.encode()) <= 63 for tag in tags)


def test_largest_attempt_id_keeps_its_tag_within_postgres_limit():
    from etl_craft.core.ownership import attempt_holder
    from etl_craft.dialects.warehouse.postgres import PostgresWarehouse

    tag = "etl-craft/" + attempt_holder(2**63 - 1, "agent-token-fingerprint")
    assert len(tag.encode()) <= 63
    assert "agent-token-fingerprint" not in tag
    assert PostgresWarehouse().session_tag_args(tag)["application_name"] == tag


def test_agent_checks_its_warehouse_fencing_before_registering(monkeypatch):
    import threading

    from etl_craft.agent import loop
    from etl_craft.core.errors import ConfigurationError
    from etl_craft.dialects.warehouse.databricks import DatabricksWarehouse
    from etl_craft.warehouse import fencing

    monkeypatch.setattr(DatabricksWarehouse, "session_fencing", False)
    monkeypatch.setattr(fencing, "warehouse_dialect", lambda config: DatabricksWarehouse())

    def refuse_client(url):
        pytest.fail("an unfenceable agent reached registration")

    monkeypatch.setattr(loop, "AgentClient", refuse_client)
    with pytest.raises(ConfigurationError, match="cannot stop"):
        loop.AgentLoop(
            SimpleNamespace(warehouse=object()),
            SimpleNamespace(api="http://localhost"),
            threading.Event(),
        )


def test_attempt_credential_keeps_the_parent_warehouse_holder_identity():
    from etl_craft.core.ownership import attempt_holder
    from etl_craft.core.text import sha256_hex
    from etl_craft.engine.resource_locks import holder_tag

    parent_holder = attempt_holder(42, sha256_hex(b"parent-agent-token"))
    child = RemoteTaskStore(
        SimpleNamespace(token="attempt-credential"), 42, lambda holder: None, parent_holder
    )
    assert child.holder_id == parent_holder
    assert child.session_tag == holder_tag(parent_holder)


@pytest.mark.parametrize(
    ("name", "message", "refused"),
    [
        ("NOT_SUPPORTED", "Target query is not running: query_1", False),
        ("NOT_SUPPORTED", "Cannot kill this query", True),
        ("PERMISSION_DENIED", "Target query is not running: query_1", True),
    ],
)
def test_trino_accepts_only_the_exact_already_finished_cancellation_response(
    name, message, refused
):
    from sqlalchemy.exc import ProgrammingError

    from etl_craft.dialects.warehouse.trino_iceberg import TrinoIcebergWarehouse

    class ProviderError(Exception):
        error_name = name

        def __init__(self):
            super().__init__(message)
            self.message = message

    calls = []
    error = ProgrammingError("CALL system.runtime.kill_query", {}, ProviderError())

    def execute(statement, parameters=None):
        sql = str(statement)
        calls.append(sql)
        if sql.startswith("CALL"):
            raise error
        if "count(*)" in sql:
            return SimpleNamespace(scalar_one=lambda: 1)
        return SimpleNamespace(all=lambda: [SimpleNamespace(query_id="query_1")])

    dialect, conn = TrinoIcebergWarehouse(), SimpleNamespace(execute=execute)
    if refused:
        with pytest.raises(ProgrammingError):
            dialect.stop_tagged(conn, "etl-craft/attempt:1")
    else:
        dialect.stop_tagged(conn, "etl-craft/attempt:1")
        assert dialect.running_tagged(conn, "etl-craft/attempt:1") == 1
    assert sum("kill_query" in sql for sql in calls) == 1


@pytest.mark.parametrize("running", [0, 1])
def test_trino_finished_cancellation_still_requires_zero_running_statements(monkeypatch, running):
    from contextlib import nullcontext

    from sqlalchemy.exc import ProgrammingError

    from etl_craft.dialects.warehouse.trino_iceberg import TrinoIcebergWarehouse

    class FinishedQueryError(Exception):
        error_name = "NOT_SUPPORTED"
        message = "Target query is not running: query_1"

    def execute(statement, parameters=None):
        sql = str(statement)
        if sql.startswith("CALL"):
            raise ProgrammingError(sql, {}, FinishedQueryError())
        if "count(*)" in sql:
            return SimpleNamespace(scalar_one=lambda: running)
        return SimpleNamespace(all=lambda: [SimpleNamespace(query_id="query_1")])

    conn, disposed = SimpleNamespace(execute=execute), []
    engine = SimpleNamespace(begin=lambda: nullcontext(conn), dispose=lambda: disposed.append(True))
    clock = iter((0, fencing.STOP_WAIT_SECONDS + 1))
    monkeypatch.setattr(fencing, "warehouse_dialect", lambda config: TrinoIcebergWarehouse())
    monkeypatch.setattr(fencing, "build_warehouse_engine", lambda config: engine)
    monkeypatch.setattr(fencing, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    config = SimpleNamespace(warehouse=object())
    if running:
        with pytest.raises(LockTimeoutError, match=r"1 warehouse statement.*still run"):
            fencing.confirm_stopped(config, "etl-craft/attempt:1")
    else:
        fencing.confirm_stopped(config, "etl-craft/attempt:1")
    assert disposed == [True]


def test_databricks_stop_check_allows_15s_retries_unanswered_stops_on_403_and_bounds_pages(
    monkeypatch,
):
    """15s timeout, retry unanswered within STOP_WAIT_SECONDS, fail once on 403, 5s extra pages."""
    import io
    from contextlib import nullcontext
    from email.message import Message
    from urllib.error import HTTPError, URLError

    from etl_craft.core.errors import SqlGuardError
    from etl_craft.dialects.warehouse import databricks_queries
    from etl_craft.dialects.warehouse.databricks import DatabricksWarehouse

    def _fake_conn():
        provider = SimpleNamespace(add_headers=lambda h: h.update({"Authorization": "Bearer t"}))
        driver = SimpleNamespace(session=SimpleNamespace(auth_provider=provider))
        return SimpleNamespace(
            connection=SimpleNamespace(dbapi_connection=driver),
            engine=SimpleNamespace(url=SimpleNamespace(host="dbc.example.com")),
        )

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    # 1. request allows 15s connection timeout, retries unanswered in confirm_stopped, and releases
    timeouts: list[object] = []
    answers = iter(
        [
            URLError(TimeoutError("handshake timed out")),
            _Resp(b'{"res": [], "has_next_page": false}'),
            _Resp(b'{"res": [], "has_next_page": false}'),
        ]
    )

    def _open_retry(req, timeout):
        timeouts.append(timeout)
        nxt = next(answers)
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt

    monkeypatch.setattr(databricks_queries, "open_request", _open_retry)
    conn = _fake_conn()
    engine = SimpleNamespace(begin=lambda: nullcontext(conn), dispose=lambda: None)
    monkeypatch.setattr(fencing, "warehouse_dialect", lambda cfg: DatabricksWarehouse())
    monkeypatch.setattr(fencing, "build_warehouse_engine", lambda cfg: engine)
    monkeypatch.setattr(fencing, "POLL_SECONDS", 0.0)
    fencing.confirm_stopped(SimpleNamespace(warehouse=object()), "etl-craft/attempt:1")
    assert timeouts[0] == 15
    assert len(timeouts) == 3

    # 2. HTTP 403 refusal is checked before URLError and fails at once (not repeated)
    calls_403 = 0

    def _open_403(req, timeout):
        nonlocal calls_403
        calls_403 += 1
        raise HTTPError(req.full_url, 403, "Forbidden", Message(), None)

    monkeypatch.setattr(databricks_queries, "open_request", _open_403)
    with pytest.raises(SqlGuardError, match="403"):
        fencing.confirm_stopped(SimpleNamespace(warehouse=object()), "etl-craft/attempt:1")
    assert calls_403 == 1

    # 3. active bounds extra pagination to 5s after a slow 12s first page without killing page 2
    from etl_craft.core.errors import WarehouseUnansweredError

    page_timeouts: list[float] = []
    clock_it = iter([112.0, 113.5])
    monkeypatch.setattr(
        databricks_queries, "time", SimpleNamespace(monotonic=lambda: next(clock_it))
    )
    pages = iter(
        [
            _Resp(b'{"res": [], "has_next_page": true, "next_page_token": "p2"}'),
            _Resp(b'{"res": [], "has_next_page": false}'),
        ]
    )

    def _open_pages(req, timeout):
        page_timeouts.append(timeout)
        return next(pages)

    monkeypatch.setattr(databricks_queries, "open_request", _open_pages)
    assert databricks_queries.active(conn, "etl-craft/attempt:1") == []
    assert page_timeouts == [15, 3.5]

    # Exceeding the 5s pagination deadline raises WarehouseUnansweredError
    clock_over = iter([200.0, 205.5])
    monkeypatch.setattr(
        databricks_queries, "time", SimpleNamespace(monotonic=lambda: next(clock_over))
    )
    monkeypatch.setattr(
        databricks_queries,
        "open_request",
        lambda req, timeout: _Resp(b'{"res": [], "has_next_page": true, "next_page_token": "p2"}'),
    )
    with pytest.raises(WarehouseUnansweredError, match="pagination exceeded 5s"):
        databricks_queries.active(conn, "etl-craft/attempt:1")
