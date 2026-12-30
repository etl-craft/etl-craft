"""The process one task attempt runs in: ``python -m etl_craft.execution.child``.

``run --task-code`` starts it with the config file and the ``task_run_id`` of the attempt, and
everything it writes (its own log records and the handler's output) is captured into the
attempt's log file. It runs the task's handler and records the outcome on the task's row. If it
dies before recording anything, the process that started it records the task ``FAILED``.

As a process (``run_as_process``) it turns SIGTERM into ``KeyboardInterrupt``, so what the
handler wrote is flushed before it is stopped, and it exits as soon as the outcome is recorded,
without waiting for threads a script left running.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import socket
import sys
import threading
from collections.abc import Callable, Sequence
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from types import FrameType
from typing import NoReturn

from sqlalchemy.engine import Engine

from etl_craft.config import ConnectorConfig, load_config
from etl_craft.core import log
from etl_craft.core.actor import SYSTEM_ACTOR, acting_as, current_actor
from etl_craft.core.definitions import using
from etl_craft.core.enums import AttemptStatus, ControlAcknowledgement, Handler, RunStatus
from etl_craft.core.error_anchors import capture_errors, error_fields, recorded_errors
from etl_craft.core.errors import EtlCraftError, ExitCode, HandlerError
from etl_craft.core.faults import fault_point
from etl_craft.core.load_rules import extract_load_rule_counts
from etl_craft.core.ownership import attempt_holder
from etl_craft.engine import attempt_starts, controls, transitions
from etl_craft.engine.connection import engine_db
from etl_craft.engine.project_scope import task_run_project_id
from etl_craft.engine.repository.load_rules import AttemptScope, record_load_rule_counts
from etl_craft.engine.repository.pipelines import current_project_id, selected_project
from etl_craft.engine.resource_locks import attempt_scope, holder_tag
from etl_craft.engine.transitions import finish_task_run
from etl_craft.execution.bundle_files import prepare_task
from etl_craft.execution.classify import classify_failure
from etl_craft.execution.context import build_task_context
from etl_craft.execution.control_flow import process_local_queries
from etl_craft.execution.leases import process_start
from etl_craft.handlers import task_log
from etl_craft.handlers.parameters import require_task_parameters
from etl_craft.handlers.registry import HandlerResult, TaskContext, format_task_log, resolve_handler
from etl_craft.warehouse.fencing import cancellation_scope, stop_current_queries

logger = logging.getLogger(__name__)

_identity: ContextVar[tuple[int, str] | None] = ContextVar("attempt_identity", default=None)


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse the task process's arguments."""
    parser = argparse.ArgumentParser(prog="etl_craft.execution.child")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--task-run-id", type=int, required=True)
    parser.add_argument("--attempt-id", type=int)
    parser.add_argument("--owner-id")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--rerun", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    parser.add_argument("--log-format", default="text")
    parser.add_argument("--channel-secrets-stdin", action="store_true")
    args = parser.parse_args(argv)
    if (args.attempt_id is None) != (args.owner_id is None):
        parser.error("--attempt-id and --owner-id must be supplied together")
    return args


def main(
    argv: Sequence[str] | None = None,
    *,
    trigger: Callable[[Engine, TaskContext], int] | None = None,
    alert: Callable[[Engine, TaskContext], HandlerResult] | None = None,
) -> int:
    """Run one task attempt; return 0 on success, else the exit status of what failed."""
    args = parse_args(argv)
    log.configure(args.log_level, args.log_format)
    config = load_config(args.config)
    engine = engine_db(config, supervised=True)
    identity = (
        (args.attempt_id, args.owner_id)
        if args.attempt_id is not None and args.owner_id is not None
        else None
    )
    token = _identity.set(identity)
    try:
        try:
            project_id = task_run_project_id(engine, args.task_run_id)
        except EtlCraftError as error:
            logger.error("could not start the task: %s", error)
            return error.exit_code
        with acting_as(SYSTEM_ACTOR), selected_project(project_id):
            return _run_bound(engine, config, args, trigger=trigger, alert=alert)
    finally:
        _identity.reset(token)
        engine.dispose()


def _run_bound(
    engine: Engine,
    config: ConnectorConfig,
    args: argparse.Namespace,
    *,
    trigger: Callable[[Engine, TaskContext], int] | None = None,
    alert: Callable[[Engine, TaskContext], HandlerResult] | None = None,
) -> int:
    with capture_errors(), log.log_context(task_run_id=args.task_run_id):
        identity = _identity.get()
        if identity is not None:
            try:
                with engine.begin() as conn:
                    row = transitions.assert_attempt(
                        conn, identity[0], args.task_run_id, identity[1]
                    )
                    started = process_start(os.getpid())
                    if row.status != AttemptStatus.CLAIMED:
                        # The supervisor acknowledged this process's start first.
                        attempt_starts.assert_started(
                            conn, row, owner=identity[1], pid=os.getpid(), process_start=started
                        )
                    else:
                        attempt_starts.ensure_attempt_started(
                            conn,
                            identity[0],
                            current_actor(),
                            owner=identity[1],
                            process=attempt_starts.StartedProcess(
                                socket.gethostname(), os.getpid(), started
                            ),
                        )
            except EtlCraftError as error:
                logger.error("could not start the attempt: %s", error)
                return error.exit_code
        try:
            context = prepare_task(
                engine,
                build_task_context(
                    engine, config, args.task_run_id, force=args.force, rerun=args.rerun
                ),
            )
        except EtlCraftError as error:
            logger.error(
                "could not start the task: %s",
                error,
                extra=error_fields(
                    logger, error, classify_failure(error, config), step="prepare task"
                ),
            )
            _record_failure(engine, args.task_run_id, error, config)
            return error.exit_code
        if args.channel_secrets_stdin:
            from etl_craft.execution.channel_credentials import read_values

            context = replace(context, _channel_values=read_values(sys.stdin))
        if context.bundle_id is not None:
            # The bundle cache stays unwritten: tasks and warehouse drivers that write relative
            # paths do so in the host project directory, as without a bundle.
            sys.dont_write_bytecode = True
            os.chdir(context.config.host_dir)
        with log.log_context(
            pipeline=context.pipeline_code,
            task=context.task_code,
            pipeline_run_id=context.pipeline_run_id,
            attempt=context.attempt,
        ):
            try:
                return run_handler(engine, context, trigger=trigger, alert=alert)
            except EtlCraftError as error:
                logger.error("attempt outcome refused: %s", error)
                return error.exit_code


def run_handler(
    engine: Engine,
    context: TaskContext,
    *,
    trigger: Callable[[Engine, TaskContext], int] | None = None,
    alert: Callable[[Engine, TaskContext], HandlerResult] | None = None,
) -> int:
    """Run ``context``'s handler and record its outcome on the task's row."""
    identity = _identity.get()
    if identity is not None:
        context = replace(context, attempt_id=identity[0], owner=identity[1])
    try:
        task_log.opening(context)
        require_task_parameters(context.handler, context.task_params)
        if "WATERMARK_SOURCE_PIPELINES" in context.task_params:
            from etl_craft.execution.reconcile import settle_sources
            from etl_craft.handlers.sql.watermarks import source_pipelines

            settle_sources(engine, context.config, source_pipelines(context.task_params))
        if context.handler == Handler.RUN_PIPELINE and trigger is not None:
            return trigger(engine, context)
        if identity is None:
            result = _invoke_handler(engine, context, alert)
        else:
            with (
                using(context._definition),
                attempt_scope(*identity),
                cancellation_scope(context.config, holder_tag(attempt_holder(*identity))),
            ):
                result = _invoke_handler(engine, context, alert)
    except EtlCraftError as error:
        if context.handler != Handler.SQL_SCRIPT:
            logger.debug("traceback", exc_info=True)
        _task_failed(engine, context, error)
        return error.exit_code
    except Exception as error:
        logger.exception(
            "task failed with an unexpected %s",
            type(error).__name__,
            extra=error_fields(
                logger,
                error,
                classify_failure(
                    error,
                    context.config,
                    script=context.handler in {Handler.PYTHON, Handler.FILE_VALIDATION},
                ),
            ),
        )
        _task_failed(engine, context, error)
        return ExitCode.UNEXPECTED
    _commit_success(engine, context, identity, result)
    fault_point("child.after_outcome")
    task_log.succeeded(result)
    return ExitCode.SUCCESS


def _commit_success(
    engine: Engine,
    context: TaskContext,
    identity: tuple[int, str] | None,
    result: HandlerResult,
) -> None:
    with engine.begin() as conn:
        finish_task_run(
            conn,
            context.task_run_id,
            status=RunStatus.SUCCESS,
            counts=result,
            offset=result.offset,
            task_log=format_task_log(result),
            attempt_id=None if identity is None else identity[0],
            owner=None if identity is None else identity[1],
        )
        if identity is not None and result.load_rule_counts:
            scope = AttemptScope(
                current_project_id("record_load_rule_counts"),
                context.pipeline_run_id,
                context.task_run_id,
                identity[0],
            )
            record_load_rule_counts(conn, scope, result.load_rule_counts)
        if identity is not None and (
            context.handler not in {Handler.PYTHON, Handler.FILE_VALIDATION}
            or process_local_queries(context.config)
        ):
            controls.acknowledge(conn, identity[0], ControlAcknowledgement.QUERIES)


def _task_failed(engine: Engine, context: TaskContext, error: BaseException) -> None:
    script = context.handler in {Handler.PYTHON, Handler.FILE_VALIDATION}
    _record_failure(
        engine,
        context.task_run_id,
        error,
        context.config,
        script=script,
        pipeline_run_id=context.pipeline_run_id,
    )


def _record_failure(
    engine: Engine,
    task_run_id: int,
    error: BaseException,
    config: ConnectorConfig,
    *,
    script: bool = False,
    pipeline_run_id: int | None = None,
) -> None:
    identity = _identity.get()
    failure = classify_failure(error, config, script=script)
    task_log.failed(error, failure)
    with engine.begin() as conn:
        if identity is not None:
            transitions.record_attempt_failure(
                conn, identity[0], failure, anchors=recorded_errors()
            )
        finish_task_run(
            conn,
            task_run_id,
            status=RunStatus.FAILED,
            error_message=str(error)
            if isinstance(error, EtlCraftError)
            else f"{type(error).__name__}: {error}",
            attempt_id=None if identity is None else identity[0],
            owner=None if identity is None else identity[1],
        )
        lr_counts = extract_load_rule_counts(error)
        if identity is not None and pipeline_run_id is not None and lr_counts:
            record_load_rule_counts(
                conn,
                AttemptScope(
                    current_project_id("record_load_rule_counts"),
                    pipeline_run_id,
                    task_run_id,
                    identity[0],
                ),
                lr_counts,
            )


def run_as_process(
    argv: Sequence[str] | None = None,
    *,
    trigger: Callable[[Engine, TaskContext], int] | None = None,
    alert: Callable[[Engine, TaskContext], HandlerResult] | None = None,
) -> NoReturn:
    """Run ``main`` as the task process and exit with its status as soon as it returns."""
    signal.signal(signal.SIGTERM, _interrupt)
    exit_now(main(argv, trigger=trigger, alert=alert))


def exit_now(code: int) -> NoReturn:
    """Flush the output and logs, and exit with ``code`` without waiting for other threads.

    The outcome is recorded by then, so a thread a script left running (a client's pool, say)
    only held the task's slot. It is named in the log, then ends with the process.
    """
    lingering = [
        thread.name
        for thread in threading.enumerate()
        if thread is not threading.main_thread() and thread.is_alive() and not thread.daemon
    ]
    if lingering:
        logger.warning(
            "exiting with %d thread(s) still running, which end with the task process: %s",
            len(lingering),
            ", ".join(lingering),
        )
    _flush()
    logging.shutdown()
    os._exit(code)


def _interrupt(signum: int, frame: FrameType | None) -> None:
    stop_current_queries()
    _flush()
    raise KeyboardInterrupt(f"stopped by {signal.Signals(signum).name}")


def _flush() -> None:
    for stream in (sys.stdout, sys.stderr):
        with suppress(OSError, ValueError):
            stream.flush()


def _invoke_handler(
    engine: Engine,
    context: TaskContext,
    alert: Callable[[Engine, TaskContext], HandlerResult] | None,
) -> HandlerResult:
    if context.handler == Handler.ALERT:
        if alert is None:
            raise HandlerError("alert task: missing service adapter; start it with etl-craft run")
        return alert(engine, context)
    return resolve_handler(context.handler)(context, engine)


if __name__ == "__main__":  # pragma: no cover - run as a separate process
    run_as_process()
