"""Bound warehouse event queries in a fresh, cancellable interpreter."""

from __future__ import annotations

import multiprocessing
import os
import signal
import threading
import time
from concurrent.futures import wait
from dataclasses import replace
from datetime import UTC, datetime
from functools import partial
from multiprocessing.connection import Connection
from typing import Any, cast
from uuid import uuid4

from etl_craft.config import ConnectorConfig
from etl_craft.core.actor import Actor, acting_as, current_actor
from etl_craft.core.enums import FailureClass
from etl_craft.core.errors import HandlerError, LockTimeoutError, TransientError
from etl_craft.core.redaction import mask_text
from etl_craft.dialects.engine import build_engine
from etl_craft.engine.resource_locks import Holder, current_holder, holder_scope, holder_tag
from etl_craft.handlers.event_wait import Event, probe
from etl_craft.warehouse.fencing import cancellation_scope, confirm_stopped, stop_current_queries
from etl_craft.warehouse.questions import LOST_SECONDS, ask

PROBE_LIMIT_SECONDS = 30


def probe_sql(
    config: ConnectorConfig, event: Event, remaining_seconds: float, cancel: threading.Event | None
) -> dict[str, Any] | None:
    """Check at most thirty seconds, or the remaining event budget; stop on cancellation."""
    context = multiprocessing.get_context("spawn")
    receive, send = context.Pipe(duplex=False)
    limit = min(PROBE_LIMIT_SECONDS, remaining_seconds)
    # A spawned interpreter starts with no actor; the probe acts as whoever asked for it.
    holder = current_holder(uuid4().hex)
    args = (send, config, event, limit, current_actor(), holder)
    completed = False
    process = context.Process(target=_query, args=args, daemon=True)
    deadline = time.monotonic() + limit
    try:
        process.start()
        send.close()
        while time.monotonic() < deadline and not (cancel and cancel.is_set()):
            if receive.poll(min(0.1, max(0, deadline - time.monotonic()))):
                try:
                    status, result = receive.recv()
                except EOFError as error:
                    raise TransientError(
                        "EVENT_SQL probe exited without a result; check the warehouse connection"
                    ) from error
                if status == "waiting":
                    raise LockTimeoutError(result)
                if status in {FailureClass.PERMANENT, FailureClass.TRANSIENT}:
                    completed = status == FailureClass.PERMANENT
                    failure_type = HandlerError if completed else TransientError
                    raise failure_type(f"EVENT_SQL probe failed: {result}")
                completed = True
                return cast("dict[str, Any] | None", result)
        if cancel and cancel.is_set():
            raise LockTimeoutError("EVENT_SQL probe interrupted by run control")
        raise TransientError(
            f"EVENT_SQL warehouse probe exceeded its {limit:g}s query limit; "
            "check the warehouse and catalog, then recover the run"
        )
    finally:
        send.close()
        receive.close()
        if process.pid is not None:
            process.join(timeout=0.1)
            if process.is_alive():
                process.terminate()
                process.join(timeout=0.5)
            if process.is_alive():
                process.kill()
                process.join()
            process.close()
            if not completed:
                _require_stopped(config, holder_tag(holder.holder_id), cancel)


def _require_stopped(config: ConnectorConfig, tag: str, cancel: threading.Event | None) -> None:
    """Confirm that an unfinished probe's queries ended; a wait being stopped waits less long."""
    stopped = ask(("stopped", tag), tag, partial(confirm_stopped, config, tag))
    while stopped.waited() < LOST_SECONDS and not (cancel and cancel.is_set()):
        if wait([stopped.answer], timeout=0.1).done:
            break
    try:
        stopped.result()
    except LockTimeoutError as error:
        raise TransientError(f"EVENT_SQL could not confirm probe cancellation: {error}") from error


def _query(
    send: Connection,
    config: ConnectorConfig,
    event: Event,
    limit: float,
    actor: Actor,
    holder: Holder,
) -> None:
    signal.signal(signal.SIGTERM, _interrupt)
    threading.Thread(target=_watch_parent, args=(limit,), daemon=True).start()
    engine = None
    try:
        # Metadata validation may hold uncommitted edits; its probe reads only the warehouse.
        engine = build_engine(config, supervised=True) if event.task_id else None
        tag = holder_tag(holder.holder_id)
        with acting_as(actor), holder_scope(holder), cancellation_scope(config, tag):
            evidence, _ = probe(
                replace(event, session_tag=tag), config, engine, datetime.now(UTC), {}, set()
            )
        send.send(("ready", evidence))
    except LockTimeoutError as error:
        send.send(("waiting", str(error)))
    except HandlerError as error:
        send.send((FailureClass.PERMANENT, mask_text(str(error))))
    except Exception as error:
        send.send((FailureClass.TRANSIENT, f"{type(error).__name__}: {mask_text(str(error))}"))
    finally:
        # Threads of the driver can keep this process open, and its parent then stops it. Without
        # a query left to cancel, that is no interruption to report.
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        if engine is not None:
            engine.dispose()
        send.close()


def _watch_parent(limit: float) -> None:
    # A killed supervisor cannot reap its probe or enforce its time limit.
    parent = multiprocessing.parent_process()
    assert parent is not None
    deadline = time.monotonic() + limit
    while parent.is_alive() and time.monotonic() < deadline:
        time.sleep(0.1)
    os._exit(1)


def _interrupt(signum: int, frame: object) -> None:
    stop_current_queries()
    raise KeyboardInterrupt(signal.Signals(signum).name)
