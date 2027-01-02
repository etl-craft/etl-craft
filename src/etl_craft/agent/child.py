"""One task process using its project files and the API's scoped task store."""

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path
from types import FrameType, TracebackType

from etl_craft import __version__
from etl_craft.agent.client import START_SECONDS, AgentClient
from etl_craft.agent.task_store import RemoteTaskStore
from etl_craft.config import ConnectorConfig, load_config
from etl_craft.config.loader_helpers import selected_agent_profiles
from etl_craft.core import log
from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.alerts import HTTP_TIMEOUT, RETRY_DELAYS
from etl_craft.core.counts import Counts
from etl_craft.core.enums import (
    SCRIPT_HANDLERS,
    ActionName,
    AgentReport,
    AttemptStatus,
    FailureClass,
    Handler,
)
from etl_craft.core.error_anchors import capture_errors, recorded_errors
from etl_craft.core.errors import ConfigurationError, EtlCraftError, ExitCode, ServerError
from etl_craft.core.failures import Failure
from etl_craft.core.load_rules import extract_load_rule_counts
from etl_craft.core.text import mask_arguments
from etl_craft.core.time import as_utc
from etl_craft.engine.resource_locks import holder_tag
from etl_craft.execution.child import exit_now
from etl_craft.execution.classify import classify_failure
from etl_craft.execution.leases import process_start
from etl_craft.handlers import task_log
from etl_craft.handlers.parameters import require_task_parameters
from etl_craft.handlers.registry import HandlerResult, TaskContext, format_task_log, resolve_handler
from etl_craft.services.operations.agent_models import AgentTask
from etl_craft.services.operations.serialization import encode, from_json
from etl_craft.warehouse.fencing import cancellation_scope, confirm_stopped, stop_current_queries

# Named explicitly: this module runs as ``python -m``, where ``__name__`` is ``"__main__"``.
logger = logging.getLogger("etl_craft.agent.child")


def _interrupt(signum: int, frame: FrameType | None) -> None:
    stop_current_queries()
    raise KeyboardInterrupt(signal.Signals(signum).name)


def _lease_deadline(lease: Path) -> float:
    """Read the supervisor's fence. A missing or invalid deadline expires immediately."""
    try:
        return float(lease.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return 0.0


def _watch(parent: int, birth: str, lease: Path) -> None:
    """Fence the entire task group even when SIGKILL removes its supervising agent."""
    waiting = threading.Event()
    while not waiting.wait(0.1):
        deadline = _lease_deadline(lease)
        if process_start(parent) != birth or time.monotonic() >= deadline:
            os.killpg(os.getpid(), signal.SIGKILL)
            return


def _arguments() -> argparse.Namespace:
    """Parse the private task-process bootstrap contract."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--api", required=True)
    parser.add_argument("--attempt-id", type=int, required=True)
    parser.add_argument("--owner-id", required=True)
    parser.add_argument("--work-file", type=Path, required=True)
    return parser.parse_args()


def main() -> int:
    """Run one handler as the engine, like a local task process, with its own error sequence."""
    with capture_errors(), acting_as(SYSTEM_ACTOR):
        return _run()


def _watch_attempt(folder: Path, parent: int, birth: str) -> None:
    """Start the lease watchdog before waiting for the supervisor."""
    threading.Thread(target=_watch, args=(parent, birth, folder / "lease"), daemon=True).start()


def _start_receipt(folder: Path, handler: str, store: RemoteTaskStore) -> object:
    """Only trigger children report their own START to execute the controller-side trigger."""
    if handler == Handler.RUN_PIPELINE:
        start = replace(
            store.request(AgentReport.START),
            pid=os.getpid(),
            process_start=process_start(os.getpid()),
        )
        return store.client.call(ActionName.AGENT_REPORT, start, timeout=START_SECONDS).data
    # The supervisor writes the receipt or stops this process; the lease watchdog ends it when
    # the supervisor is gone.
    receipt = folder / "started"
    while not receipt.is_file():
        time.sleep(0.05)
    return json.loads(receipt.read_text(encoding="utf-8"))


def _write_result(folder: Path, result: AgentTask) -> None:
    payload = encode(result)
    assert isinstance(payload, dict)
    _publish(folder, mask_arguments(payload))


def _publish(folder: Path, result: object) -> None:
    """Write the result in one step: this process can be killed at any moment."""
    pending = folder / "result.new"
    pending.write_text(json.dumps(result), encoding="utf-8")
    pending.replace(folder / "result")


def _run() -> int:
    args = _arguments()
    signal.signal(signal.SIGTERM, _interrupt)
    log.configure("INFO", "text")
    work = json.loads(args.work_file.read_text(encoding="utf-8"))
    folder = args.work_file.parent
    _watch_attempt(folder, work["parent"], work["birth"])
    with selected_agent_profiles(work.get("profiles", {})):
        config = load_config(args.config, agent=True)
    context = from_json(TaskContext, work["task"] | {"config": encode(config)})
    store = RemoteTaskStore(
        AgentClient(
            args.api,
            token=work.pop("credential"),
            deadline=lambda _: _lease_deadline(folder / "lease"),
        ),
        args.attempt_id,
        lambda holder_id: confirm_stopped(config, holder_tag(holder_id)),
        work["holder_id"],
        files_dir=folder,
    )
    started = _start_receipt(folder, context.handler, store)
    if isinstance(started, dict) and started.get("trigger"):
        _publish(folder, {"trigger": True})
        return ExitCode.SUCCESS
    context = started_context(context, started)
    result = AgentTask(
        version=__version__,
        attempt_id=args.attempt_id,
        operation=AgentReport.END,
        status=AttemptStatus.FAILED,
        exit_code=ExitCode.UNEXPECTED,
    )
    cancellation = None
    try:
        if context.bundle_id is None:
            raise ConfigurationError(
                f"attempt {args.attempt_id}: no pinned bundle; expected a published project; "
                "publish a bundle and start a new run"
            )
        with selected_agent_profiles(work.get("profiles", {})):
            config = _load_bundle(store, config, context.bundle_id)
        context = replace(context, config=config)
        sys.dont_write_bytecode = True
        os.chdir(config.project_dir)
        with cancellation_scope(config, store.session_tag) as cancellation:
            counts = _handler(context, store)
        result = replace(
            result,
            status=AttemptStatus.SUCCESS,
            counts=Counts(**counts.parameters()),
            load_rule_counts=counts.load_rule_counts,
            offset=counts.offset,
            task_log=format_task_log(counts),
            exit_code=ExitCode.SUCCESS,
        )
    except KeyboardInterrupt:
        result = replace(result, error_message="task stopped by its agent")
    except Exception as error:
        # The process hook logs the failure after its classified ending has been saved.
        failure = classify_failure(error, config, script=context.handler in SCRIPT_HANDLERS)
        task_log.failed(error, failure)
        result = replace(
            result,
            error_message=str(error),
            load_rule_counts=extract_load_rule_counts(error),
            failure=failure,
            error_anchors=recorded_errors(),
            exit_code=error.exit_code if isinstance(error, EtlCraftError) else ExitCode.UNEXPECTED,
        )
        raise
    finally:
        if cancellation is not None and cancellation.found_queries:
            (folder / "warehouse-queries").touch()
        _write_result(folder, result)
    return int(result.exit_code or 0)


def _load_bundle(
    store: RemoteTaskStore, config: ConnectorConfig, bundle_id: str
) -> ConnectorConfig:
    """Fetch the pinned project, saying so in the task log: on a busy host it can take a while."""
    logger.info("loading project bundle %s", bundle_id)
    loading = time.monotonic()
    loaded = store.project(config, bundle_id)
    logger.info("loaded project bundle in %.1fs", time.monotonic() - loading)
    return loaded


def failed(kind: type[BaseException], error: BaseException, trace: TracebackType | None) -> None:
    """Log a masked process-boundary failure and exit without waiting for script threads."""
    logger.error("agent task failed", exc_info=(kind, error, trace))
    if isinstance(error, EtlCraftError):
        escaped_ending(_arguments(), error)
    exit_now(error.exit_code if isinstance(error, EtlCraftError) else ExitCode.UNEXPECTED)


def escaped_ending(args: argparse.Namespace, error: EtlCraftError) -> None:
    """Keep the cause of an error that escaped before the process wrote its ending."""
    folder = args.work_file.parent
    if (folder / "result").is_file():
        return
    _write_result(
        folder,
        AgentTask(
            version=__version__,
            attempt_id=args.attempt_id,
            operation=AgentReport.END,
            status=AttemptStatus.FAILED,
            error_message=f"{type(error).__name__}: {error}",
            load_rule_counts=extract_load_rule_counts(error),
            exit_code=error.exit_code,
            # A trigger's start report got lost: another attempt finds the same child run.
            failure=Failure(FailureClass.TRANSIENT, type(error).__name__)
            if isinstance(error, ServerError)
            else None,
        ),
    )


def started_context(context: TaskContext, started: object) -> TaskContext:
    """Require the Engine DB start in the agent protocol before invoking a handler."""
    if not isinstance(started, dict) or not isinstance(started.get("started_at"), str):
        raise ConfigurationError(
            "agent START response lacks an Engine DB started_at; upgrade the controller "
            f"and agent to etl-craft {__version__} together"
        )
    return replace(context, started_at=as_utc(started["started_at"]))


def _handler(context: TaskContext, store: RemoteTaskStore) -> HandlerResult:
    task_log.opening(context)
    require_task_parameters(context.handler, context.task_params)
    result = _result(context, store)
    task_log.succeeded(result)
    return result


def _result(context: TaskContext, store: RemoteTaskStore) -> HandlerResult:
    if context.handler == Handler.ALERT:
        reply = store.client.call(
            ActionName.AGENT_REPORT,
            store.request(AgentReport.ALERT),
            timeout=4 * HTTP_TIMEOUT + sum(RETRY_DELAYS) + 5,
        )
        return from_json(HandlerResult, reply.data)
    return resolve_handler(context.handler)(context, store)


if __name__ == "__main__":
    sys.excepthook = failed
    exit_now(main())
