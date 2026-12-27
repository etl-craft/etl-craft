"""Connecting to the Engine DB."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from timeit import repeat
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from etl_craft.config import ConnectorConfig
from etl_craft.core.errors import ConfigurationError
from etl_craft.dialects.engine import build_engine, for_engine
from etl_craft.engine.audit import register_engine
from etl_craft.engine.queries import statement

MAX_CALL_MS = 20


def engine_db(config: ConnectorConfig, **engine_kwargs: Any) -> Engine:
    """Build the active Engine profile and record a scoped command request when present.

    Parent processes use the declared pool ceiling; supervised children use NullPool.
    """
    if engine_kwargs.get("supervised"):
        engine_kwargs.setdefault("poolclass", NullPool)
    elif "poolclass" not in engine_kwargs:
        engine_kwargs.setdefault("pool_size", config.db_pool_size)
        engine_kwargs.setdefault("max_overflow", 0)
    engine = build_engine(config, **engine_kwargs)
    try:
        register_engine(engine)
        engine.update_execution_options(reparse_required=True)
    except SQLAlchemyError as error:
        engine.dispose()
        raise ConfigurationError(f"could not connect to the Engine DB: {error}") from error
    return engine


def check_reachable(engine: Engine, schema: str = "") -> None:
    """Connect once; ``ConfigurationError`` when the Engine DB or its ``schema`` is unusable.

    Every command needs the Engine DB, so an unreachable one, or a schema that does not exist,
    is a configuration problem.
    """
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
            problem = for_engine(engine).schema_problem(conn, schema) if schema else None
    except SQLAlchemyError as error:
        raise ConfigurationError(f"could not connect to the Engine DB: {error}") from error
    if problem is not None:
        raise ConfigurationError(problem)


def distance(engine: Engine) -> tuple[bool, str]:
    """Time one PostgreSQL call, and tell whether it is short enough not to slow every task."""
    with engine.connect() as conn:
        clock = statement(conn, "engine_clock")
        conn.execute(clock)
        took = min(repeat(lambda: conn.execute(clock).scalar_one(), number=1)) * 1000
    if took < MAX_CALL_MS:
        return True, f"{took:.1f} ms a call"
    return False, (
        f"{took:.0f} ms a call from this host; expected under {MAX_CALL_MS} ms, because one task "
        f"start takes about 55 calls, {55 * took / 1000:.1f} s here; "
        "run the API, UI and controller near the Engine DB"
    )


@contextmanager
def read_snapshot(engine: Engine) -> Iterator[Connection]:
    """Read related views in one stable transaction, including concurrent PostgreSQL writes."""
    with engine.connect() as conn:
        conn = for_engine(engine).snapshot(conn)
        with conn.begin():
            yield conn
