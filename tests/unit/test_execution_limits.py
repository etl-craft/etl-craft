import pytest

from etl_craft.config import (
    ConnectionProfile,
    ConnectorConfig,
    ExecutionLimits,
    SourceConfig,
)
from etl_craft.core.errors import HandlerError, MetadataError
from etl_craft.execution.limits import task_timeout_seconds
from etl_craft.handlers import registry
from etl_craft.handlers.registry import HandlerResult, format_task_log

pytestmark = pytest.mark.unit

CONFIG = ConnectorConfig(
    source=SourceConfig("environment"),
    engine=ConnectionProfile("ENGINE", "d", "jdbc:sqlite:e", "", "NONE"),
    limits=ExecutionLimits(task_timeout_seconds=600),
)


@pytest.mark.parametrize(
    ("params", "expected"),
    [({}, 600), ({"TASK_TIMEOUT_SECONDS": "30"}, 30), ({"TASK_TIMEOUT_SECONDS": "0"}, 0)],
)
def test_task_timeout(params, expected):
    assert task_timeout_seconds(params, CONFIG, task="P.t") == expected


@pytest.mark.parametrize(
    ("value", "message"), [("soon", "not a whole number"), ("-1", "must not be negative")]
)
def test_a_bad_task_timeout(value, message):
    with pytest.raises(MetadataError, match=message):
        task_timeout_seconds({"TASK_TIMEOUT_SECONDS": value}, CONFIG, task="P.t")


def test_format_task_log():
    assert format_task_log(HandlerResult()) is None
    assert format_task_log(HandlerResult(source_count=2, delete_count=0)) == (
        "SOURCE_COUNT = 2\nDELETE_COUNT = 0"
    )
    # The counts first, then the handler's own values.
    assert format_task_log(HandlerResult(source_count=1, variables={"A": 1, "B": None})) == (
        "SOURCE_COUNT = 1\nA = 1"
    )


def test_resolve_handler(monkeypatch):
    monkeypatch.setitem(registry.HANDLERS, "SQL", "etl_craft.handlers.registry:format_task_log")
    assert registry.resolve_handler("SQL") is format_task_log
    with pytest.raises(HandlerError, match="no handler is installed for TASK_TYPE 'ALERT'"):
        registry.resolve_handler("ALERT")
