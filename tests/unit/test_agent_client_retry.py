"""Agent requests preserve their identity when the transport loses a response."""

import json
from urllib.error import URLError

import pytest

from etl_craft import __version__
from etl_craft.agent import client as transport
from etl_craft.core.enums import ActionName
from etl_craft.core.errors import ServerError
from etl_craft.services.operations.agent_models import AgentLog, AgentReply

pytestmark = pytest.mark.unit


def test_lost_log_response_reuses_request_key(monkeypatch):
    requests = []

    def exchange(self, message, timeout):
        requests.append(json.loads(message.data))
        if len(requests) == 1:
            raise URLError("connection lost")
        return AgentReply()

    monkeypatch.setattr(transport.AgentClient, "_read", exchange)
    monkeypatch.setattr(transport.time, "sleep", lambda _: None)
    client = transport.AgentClient("http://localhost:8000", token="agent-test")
    client.call(
        ActionName.AGENT_LOG,
        AgentLog(version=__version__, attempt_id=7, sequence=0, content="started"),
    )
    first, second = requests
    assert first["request_key"]
    assert first == second


def test_expired_lease_prevents_agent_exchange(monkeypatch):
    from etl_craft.core.errors import AgentApiRetryExhaustedError

    def exchange(self, message, timeout):
        pytest.fail("an expired attempt must not send a request")

    monkeypatch.setattr(transport.AgentClient, "_read", exchange)
    client = transport.AgentClient(
        "http://localhost:8000", token="agent-test", deadline=lambda _: 0
    )
    with pytest.raises(AgentApiRetryExhaustedError, match=r"tried for .* across 0 call"):
        client.call(
            ActionName.AGENT_LOG,
            AgentLog(version=__version__, attempt_id=7, sequence=0, content="started"),
        )


def test_fenced_ending_is_not_retried(monkeypatch):
    from io import BytesIO
    from urllib.error import HTTPError

    from etl_craft.core.enums import AgentReport, AttemptStatus
    from etl_craft.core.errors import ExitCode, StaleTransitionError
    from etl_craft.services.operations.agent_models import AgentTask

    attempts = []

    def exchange(self, message, timeout):
        attempts.append(message)
        body = json.dumps(
            {"exit_code": ExitCode.STALE_TRANSITION, "message": "attempt is fenced"}
        ).encode()
        raise HTTPError(message.full_url, 409, "Conflict", {}, BytesIO(body))

    monkeypatch.setattr(transport.AgentClient, "_read", exchange)
    client = transport.AgentClient("http://localhost:8000", token="agent-test")
    with pytest.raises(StaleTransitionError, match="fenced"):
        client.call(
            ActionName.AGENT_REPORT,
            AgentTask(
                version=__version__,
                attempt_id=7,
                operation=AgentReport.END,
                status=AttemptStatus.SUCCESS,
            ),
        )
    assert len(attempts) == 1


def test_a_start_without_an_answer_says_how_long_the_api_had(monkeypatch):
    """A running API can be too slow, so the message must not only say that it is down."""
    from etl_craft.core.enums import AgentReport
    from etl_craft.services.operations.agent_models import AgentTask

    def exchange(self, message, timeout):
        raise TimeoutError("The read operation timed out")

    monkeypatch.setattr(transport.AgentClient, "_read", exchange)
    client = transport.AgentClient("http://localhost:8000", token="agent-test")
    start = AgentTask(version=__version__, attempt_id=7, operation=AgentReport.START, pid=1)
    with pytest.raises(ServerError, match=r"no answer within 35 s.*`etl-craft doctor`"):
        client.call(ActionName.AGENT_REPORT, start, timeout=transport.START_SECONDS)


def test_a_lock_release_that_times_out_twice_is_sent_again_with_one_key(monkeypatch):
    from etl_craft.core.enums import AgentReport
    from etl_craft.services.operations.agent_models import AgentTask

    requests = []

    def exchange(self, message, timeout):
        requests.append(json.loads(message.data))
        if len(requests) < 3:
            raise TimeoutError("The read operation timed out")
        return AgentReply()

    monkeypatch.setattr(transport.AgentClient, "_read", exchange)
    monkeypatch.setattr(transport.time, "sleep", lambda _: None)
    client = transport.AgentClient("http://localhost:8000", token="agent-test")
    client.call(
        ActionName.AGENT_REPORT,
        AgentTask(version=__version__, attempt_id=7, operation=AgentReport.UNLOCK, lock_key=42),
    )
    assert len(requests) == 3
    assert requests[0]["request_key"]
    assert requests[0] == requests[1] == requests[2]


def test_a_lock_request_is_retried_after_a_timeout(monkeypatch):
    from etl_craft.core.enums import AgentReport
    from etl_craft.services.operations.agent_models import AgentTask

    calls = []

    def exchange(self, message, timeout):
        calls.append(message)
        if len(calls) == 1:
            raise TimeoutError("The read operation timed out")
        return AgentReply(data={"acquired": True})

    monkeypatch.setattr(transport.AgentClient, "_read", exchange)
    monkeypatch.setattr(transport.time, "sleep", lambda _: None)
    client = transport.AgentClient("http://localhost:8000", token="agent-test")
    reply = client.call(
        ActionName.AGENT_REPORT,
        AgentTask(version=__version__, attempt_id=7, operation=AgentReport.LOCK, lock_key=42),
    )
    assert reply.data == {"acquired": True}
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("error", "expected"),
    [(TimeoutError(), [5, 10, 20]), (URLError(ConnectionRefusedError()), [5, 5, 5])],
)
def test_a_repeated_read_gets_more_time_only_from_an_api_that_answers_slowly(
    monkeypatch, error, expected
):
    """With a far Engine DB one read can take longer than 5 s, and each repeat starts over."""
    from etl_craft.core.enums import AgentReport
    from etl_craft.services.operations.agent_models import AgentTask

    waits = []

    def exchange(self, message, timeout):
        waits.append(timeout)
        if len(waits) < 3:
            raise error
        return AgentReply()

    monkeypatch.setattr(transport.AgentClient, "_read", exchange)
    monkeypatch.setattr(transport.time, "sleep", lambda _: None)
    client = transport.AgentClient("http://localhost:8000", token="agent-test")
    client.call(
        ActionName.AGENT_REPORT,
        AgentTask(version=__version__, attempt_id=7, operation=AgentReport.STATE),
    )
    assert waits == expected


@pytest.mark.parametrize(
    "operation", ["ITEM_EVENT", "PROTECTION_EVENT", "SCRATCH_EVENT", "WATERMARK"]
)
def test_a_recorded_report_is_retried_under_one_request_key(monkeypatch, operation):
    from etl_craft.core.enums import AgentReport
    from etl_craft.services.operations.agent_models import AgentTask

    requests = []

    def exchange(self, message, timeout):
        requests.append(json.loads(message.data))
        if len(requests) == 1:
            raise TimeoutError("The read operation timed out")
        return AgentReply()

    monkeypatch.setattr(transport.AgentClient, "_read", exchange)
    monkeypatch.setattr(transport.time, "sleep", lambda _: None)
    client = transport.AgentClient("http://localhost:8000", token="agent-test")
    client.call(
        ActionName.AGENT_REPORT,
        AgentTask(version=__version__, attempt_id=7, operation=AgentReport(operation)),
    )
    first, second = requests
    assert first["request_key"] and first == second


@pytest.mark.parametrize("operation", ["CANCEL", "SCRATCH_LEFTOVERS"])
def test_a_report_the_api_recognises_is_retried_after_a_timeout(monkeypatch, operation):
    from etl_craft.core.enums import AgentReport
    from etl_craft.services.operations.agent_models import AgentTask

    calls = []

    def exchange(self, message, timeout):
        calls.append(message)
        if len(calls) == 1:
            raise TimeoutError("The read operation timed out")
        return AgentReply()

    monkeypatch.setattr(transport.AgentClient, "_read", exchange)
    monkeypatch.setattr(transport.time, "sleep", lambda _: None)
    client = transport.AgentClient("http://localhost:8000", token="agent-test")
    client.call(
        ActionName.AGENT_REPORT,
        AgentTask(version=__version__, attempt_id=7, operation=AgentReport(operation)),
    )
    assert len(calls) == 2
