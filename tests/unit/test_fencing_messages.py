"""A lock takeover that cannot stop the old holder's statements names the remedy."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import ProgrammingError

from etl_craft.core.errors import LockTimeoutError
from etl_craft.dialects.warehouse.duckdb import DuckDBWarehouse
from etl_craft.warehouse import fencing

pytestmark = pytest.mark.unit


def test_a_refused_stop_names_the_login_right_it_needs(monkeypatch):
    denied = ProgrammingError("CALL system.runtime.kill_query(...)", {}, Exception("Access Denied"))

    def stop_tagged(conn, tag):
        raise denied

    dialect = SimpleNamespace(
        session_fencing=True,
        process_local_queries=False,
        stop_ends_sessions=False,
        stop_tagged=stop_tagged,
    )
    engine = SimpleNamespace(begin=nullcontext, dispose=lambda: None)
    monkeypatch.setattr(fencing, "warehouse_dialect", lambda config: dialect)
    monkeypatch.setattr(fencing, "build_warehouse_engine", lambda config: engine)
    with pytest.raises(LockTimeoutError) as raised:
        fencing.confirm_stopped(SimpleNamespace(warehouse=object()), "etl-craft/attempt:1")
    message = str(raised.value)
    assert "etl-craft/attempt:1" in message and "Access Denied" in message
    assert "its login may stop its own statements" in message


def test_an_embedded_warehouse_is_not_opened_to_confirm_a_stop(monkeypatch):
    """Another process may have the DuckDB file, and that refusal would hide its own cause."""
    opened = Mock()
    monkeypatch.setattr(fencing, "warehouse_dialect", lambda config: DuckDBWarehouse())
    monkeypatch.setattr(fencing, "build_warehouse_engine", opened)
    fencing.confirm_stopped(SimpleNamespace(warehouse=object()), "etl-craft/attempt:1")
    opened.assert_not_called()
