"""Confirm an expired lock holder's warehouse statements are gone before its lock moves.

A statement keeps running on a warehouse server after its client dies, and may still commit.
So a new holder stops the expired holder's tagged statements and waits until none remain; only
then may the lock pass. Asking is not enough: a cancel can race the statement's own commit.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError

from etl_craft.config import ConnectionProfile, ConnectorConfig
from etl_craft.core.errors import EtlCraftError, LockTimeoutError, WarehouseUnansweredError
from etl_craft.core.redaction import mask_text
from etl_craft.warehouse.connection import (
    build_warehouse_engine,
    discard_task_connections,
    warehouse_dialect,
    warehouse_target_label,
)

logger = logging.getLogger(__name__)


@dataclass
class Cancellation:
    """A signal remains cancellation even if a driver replaces the interrupt with its error."""

    config: ConnectorConfig
    tag: str
    requested: bool = False
    found_queries: bool = False


_cancellation: ContextVar[Cancellation | None] = ContextVar("query_cancellation", default=None)

# Well under what a supervisor waits (``questions.ANSWER_SECONDS``), so that it hears which
# statements still run rather than that no answer came.
STOP_WAIT_SECONDS = 20
POLL_SECONDS = 0.5


def cluster_problem(config: ConnectorConfig) -> str | None:
    """Why cluster execution cannot fence this deployment's warehouse, or ``None``."""
    if config.warehouse is None:
        return None
    dialect = warehouse_dialect(config)
    if dialect.session_fencing:
        return None
    return (
        f"Deployment.Topology is CONTROLLER_AGENTS, but a {dialect.spec.display_name} warehouse "
        "cannot stop an expired holder's statements, so a lock could pass while its query "
        "still writes; use local execution (Deployment.Topology LAPTOP or CONTROLLER)"
    )


def confirm_stopped(
    config: ConnectorConfig, tag: str, *, observed: Callable[[], None] | None = None
) -> None:
    """Stop every statement labelled ``tag`` and return once none remains running.

    A warehouse without session fencing runs only local execution (``cluster_problem``
    refuses the cluster), where reconciliation has already verified the holder's process
    ended; its server statements are not stopped. An embedded warehouse runs nothing outside a
    process, and a DuckDB file stays closed to others while the holder's process has it open.

    A task may stop its own statements after a failure and go on, to a retry or its next item.
    Where the stop ends whole sessions, the task's pooled connections under ``tag`` are dropped.
    """
    if config.warehouse is None:
        return
    dialect = warehouse_dialect(config)
    if dialect.process_local_queries or not dialect.session_fencing:
        return
    deadline = time.monotonic() + STOP_WAIT_SECONDS
    engine = build_warehouse_engine(config)
    try:
        while True:
            try:
                # One transaction per check: PostgreSQL keeps one activity snapshot per transaction.
                with engine.begin() as conn:
                    stopped = dialect.stop_tagged(conn, tag)
                    if stopped and observed is not None:
                        observed()
                with engine.begin() as conn:
                    running = dialect.running_tagged(conn, tag)
            except WarehouseUnansweredError as error:
                if time.monotonic() >= deadline:
                    raise LockTimeoutError(
                        f"cannot confirm that statements tagged {tag} stopped within "
                        f"{STOP_WAIT_SECONDS}s (no answer from warehouse: {error}); "
                        "check the warehouse connection and query history, then retry"
                    ) from error
                time.sleep(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))
                continue
            if running == 0:
                return
            if time.monotonic() >= deadline:
                raise LockTimeoutError(
                    f"{running} warehouse statement(s) tagged {tag} still run after "
                    f"{STOP_WAIT_SECONDS}s; stop them in the warehouse, then retry"
                )
            time.sleep(POLL_SECONDS)
    except SQLAlchemyError as error:
        label = (
            warehouse_target_label(config)
            if isinstance(config.warehouse, ConnectionProfile)
            else "warehouse"
        )
        raise LockTimeoutError(
            f"cannot confirm that statements tagged {tag} stopped on {label}: "
            f"{type(error).__name__}: {mask_text(str(error))}; check the warehouse connection "
            "and that its login may stop its own statements (Deploying agents lists the right per "
            "warehouse), then retry"
        ) from error
    finally:
        engine.dispose()
        if dialect.stop_ends_sessions:
            discard_task_connections(tag)


def require_absent(config: ConnectorConfig, tag: str) -> None:
    """Verify absence without cancelling a running query or assuming process exit."""
    dialect = warehouse_dialect(config)
    if not dialect.session_fencing:
        raise LockTimeoutError(
            f"{tag}: {dialect.spec.display_name} cannot verify tagged query absence; "
            "use a warehouse with a query acknowledgement adapter before attesting"
        )
    engine = build_warehouse_engine(config, session_tag=None)
    try:
        with engine.connect() as conn:
            count = dialect.running_tagged(conn, tag)
        if count:
            raise LockTimeoutError(
                f"{tag}: {count} tagged warehouse queries still running; expected zero; "
                "stop them through their owning process or warehouse, then reconcile again"
            )
    except SQLAlchemyError as error:
        raise LockTimeoutError(
            f"{tag}: query absence could not be verified ({type(error).__name__}); "
            "restore warehouse access before reconciling"
        ) from error
    finally:
        engine.dispose()


@contextmanager
def cancellation_scope(config: ConnectorConfig, tag: str) -> Iterator[Cancellation]:
    """Bind the session identity a task or probe's SIGTERM handler must cancel."""
    state = Cancellation(config, tag)
    token = _cancellation.set(state)
    try:
        try:
            yield state
        except Exception as error:
            if state.requested:
                raise KeyboardInterrupt("warehouse task cancelled") from error
            raise
        if state.requested:
            raise KeyboardInterrupt("warehouse task cancelled")
    finally:
        _cancellation.reset(token)


def stop_current_queries() -> None:
    """Cancel before exiting on SIGTERM; the supervisor independently confirms after exit."""
    scope = _cancellation.get()
    if scope is None:
        return
    scope.requested = True
    config, tag = scope.config, scope.tag
    if config.warehouse is None or warehouse_dialect(config).process_local_queries:
        logger.info("%s: stopping the embedded warehouse process ends its query", tag)
        return
    if not warehouse_dialect(config).session_fencing:
        logger.warning("%s: only the process is stopping; warehouse queries are unconfirmed", tag)
        return
    try:
        confirm_stopped(config, tag, observed=lambda: setattr(scope, "found_queries", True))
        logger.info("%s: warehouse queries confirmed stopped", tag)
    except EtlCraftError as error:
        logger.error("%s: warehouse cancellation remains unconfirmed: %s", tag, error)
