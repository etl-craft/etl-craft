"""Register, claim, supervise and drain whole task processes through the API alone."""

from __future__ import annotations

import json
import logging
import os
import signal
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from itertools import takewhile
from pathlib import Path

from etl_craft import __version__
from etl_craft.agent.client import START_SECONDS, AgentClient
from etl_craft.agent.renewal import renewal_marker
from etl_craft.agent.running_task import RunningTask
from etl_craft.agent.samples import SampledChild, sample
from etl_craft.config import ConnectorConfig
from etl_craft.core import log
from etl_craft.core.agent_resources import NO_DECLARATION, DeclaredCapacity, report
from etl_craft.core.enums import (
    ActionName,
    AgentCommand,
    AgentReport,
    AgentStatus,
    AttemptStatus,
    FailureClass,
    Handler,
    SecretsSource,
    SlotKind,
)
from etl_craft.core.errors import (
    ConfigurationError,
    EtlCraftError,
    RunStateError,
    ServerError,
    StaleTransitionError,
)
from etl_craft.core.failures import Failure
from etl_craft.core.faults import fault_point
from etl_craft.core.ownership import attempt_holder
from etl_craft.core.placement import slot_kind
from etl_craft.core.resources import MIB, Ceilings, discover
from etl_craft.core.text import is_secret_name, sha256_hex
from etl_craft.engine.resource_locks import holder_tag
from etl_craft.execution.child_environment import child_environment
from etl_craft.execution.control_flow import process_local_queries
from etl_craft.execution.leases import owner_id, process_start
from etl_craft.execution.processes import ChildResult, ChildSpec, run_child
from etl_craft.execution.query_cancellation import (
    ask_confirmation,
    confirm_promptly,
    pending_reason,
)
from etl_craft.services.operations.agent_models import (
    AgentClaim,
    AgentLog,
    AgentRegister,
    AgentRenew,
    AgentRequest,
    AgentTask,
)
from etl_craft.services.operations.serialization import from_json
from etl_craft.warehouse.fencing import cluster_problem
from etl_craft.warehouse.questions import Question

logger = logging.getLogger(__name__)
FENCE_MARGIN = 15
CONFIRM_AGAIN_SECONDS = 15
"""How long to wait before asking again whether what a task left behind has stopped."""


@dataclass(frozen=True)
class AgentOptions:
    """The agent's project and explicitly requested ceilings; no Engine DB settings."""

    api: str
    pool: str
    ceilings: Ceilings
    drain_seconds: float = 300
    declared: DeclaredCapacity = NO_DECLARATION


@dataclass(frozen=True)
class Work:
    """A claim's task metadata and remaining lease budget, supplied by the API."""

    task: dict[str, object]
    lease_seconds: float
    timeout_seconds: int
    credential: str
    holder_id: str


class AgentLoop:
    """Renew and fence independently of claim polls and slow log uploads."""

    def __init__(
        self, config: ConnectorConfig, options: AgentOptions, stop: threading.Event
    ) -> None:
        """Prepare local process supervision without constructing an Engine DB engine."""
        if problem := cluster_problem(config):
            raise ConfigurationError(problem)
        self.config, self.options, self.stop = config, options, stop
        self.client = AgentClient(options.api, deadline=self._api_deadline)
        self.tasks: dict[int, RunningTask] = {}
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.wake = threading.Event()
        self.status = AgentStatus.ACTIVE
        self.error: EtlCraftError | None = None
        self.owner = ""
        self.birth = process_start(os.getpid())
        if self.birth is None:
            raise RunStateError(
                "agent process birth identity is unavailable; run on a supported process host"
            )
        self.commands: tuple[int, ...] = ()
        self.pause = 0.1
        measured = report(options.ceilings, options.declared)
        self.resources = measured
        logger.info(
            "dedicated agent %s (%s): memory %.0f MB; reserve and supervisor %.0f MB; "
            "Python slots %d (%s)",
            measured.host,
            measured.sizing.topology,
            (measured.allocation.memory.value or 0) / MIB,
            (measured.sizing.reserve_memory or 0) / MIB,
            measured.sizing.python_slots.value,
            measured.sizing.python_slots.reason,
        )
        self.executor = ThreadPoolExecutor(
            max(1, measured.sizing.task_slots.value), thread_name_prefix="agent-task"
        )

    def _background(self, call: Callable[[], None]) -> None:
        """Record unexpected supervisor-thread failures and stop the process safely."""
        try:
            call()
        except Exception as error:
            # This process boundary stops all supervised writers before returning an error.
            logger.exception("agent background supervision failed")
            self.error = ServerError(
                f"agent supervision failed ({type(error).__name__}); inspect the agent log"
            )
            self.stop.set()
            raise self.error from None

    def snapshot(self) -> tuple[RunningTask, ...]:
        """Keep heartbeat and log processing from racing task joins and departures."""
        with self.lock:
            return tuple(self.tasks.values())

    def _api_deadline(self, request: AgentRequest) -> float | None:
        """Use the attempt's current lease, including renewals made by the heartbeat thread.

        A fenced attempt has none left: its exit is still reported, and others are renewed.
        """
        attempt_ids: tuple[int, ...]
        if isinstance(request, (AgentTask, AgentLog)):
            attempt_ids = (request.attempt_id,)
        elif isinstance(request, AgentRenew):
            attempt_ids = request.attempts
        else:
            return None
        with self.lock:
            owned = (self.tasks.get(key) for key in attempt_ids)
            return min((t.deadline for t in owned if t is not None and not t.fenced), default=None)

    def serve(self) -> None:
        """Stay outbound-only; retain processes only while their conservative lease permits."""
        renewal_marker(self.config.host_dir).unlink(missing_ok=True)
        registered = self.client.call(
            ActionName.AGENT_REGISTER,
            AgentRegister(
                version=__version__,
                pool=self.options.pool,
                resources=self.resources,
                instance_id=os.environ.get("ETL_CRAFT_AGENT_INSTANCE_ID") or owner_id(),
            ),
        )
        if not isinstance(registered.data, dict):
            raise ServerError("agent registration: expected identity; check the API version")
        self.owner = str(registered.data["agent_id"])
        heartbeat = threading.Thread(
            target=self._background, args=(self._heartbeats,), name="agent-renew", daemon=True
        )
        monitor = threading.Thread(
            target=self._background, args=(self._monitor,), name="agent-monitor", daemon=True
        )
        heartbeat.start()
        monitor.start()
        try:
            while not self.stop.is_set():
                self._claim()
            self.status = AgentStatus.DRAINING
            self.wake.set()
            deadline = time.monotonic() + self.options.drain_seconds
            while self.snapshot() and time.monotonic() < deadline and self.error is None:
                self.closed.wait(0.1)
            for task in self.snapshot():
                task.forced_status, task.forced_message = AttemptStatus.FAILED, "agent drained"
                task.cancel.set()
            while self.snapshot() and self.error is None:
                self.closed.wait(0.1)
            if self.error is not None:
                raise self.error
            self.client.call(ActionName.AGENT_DEREGISTER, AgentRequest(version=__version__))
        finally:
            self.closed.set()
            self.wake.set()
            for task in self.snapshot():
                task.cancel.set()
            self.executor.shutdown(wait=True, cancel_futures=True)
            heartbeat.join(timeout=6)
            monitor.join(timeout=6)
            for task in self.snapshot():
                task.temporary.cleanup()

    def _room(self, kind: SlotKind, starting: RunningTask | None = None) -> bool:
        """Whether a process of this kind fits beside those that still run.

        A starting task counts only those claimed before it, so two never wait for each other.
        """
        before = takewhile(lambda task: task is not starting, self.snapshot())
        alive = [task.kind for task in before if task.alive()]
        sizing = self.resources.sizing
        limit = sizing.python_slots if kind == SlotKind.PYTHON else sizing.warehouse_slots
        return len(alive) < max(1, sizing.task_slots.value) and alive.count(kind) < max(
            1, limit.value
        )

    def _claim(self) -> None:
        # The API counts the attempts this agent owns, so a poll opened while it is full claims
        # as soon as one ends. It stops counting a fenced one before its process has exited.
        abandoned = any(task.fenced and task.alive() for task in self.snapshot())
        kinds = tuple(
            kind
            for kind in SlotKind
            if self.status == AgentStatus.ACTIVE and (not abandoned or self._room(kind))
        )
        started = time.monotonic()
        try:
            reply = self.client.call(
                ActionName.AGENT_CLAIM,
                AgentClaim(version=__version__, free_kinds=kinds),
                timeout=35,
            )
        except ServerError:
            self.stop.wait(1)
            return
        data = reply.data if isinstance(reply.data, dict) else {}
        if data.get("controls_pending"):
            for attempt_id in data.get("cleanup", []):
                self._cleanup(int(str(attempt_id)))
            self.wake.set()
            # The API answers at once while a stop is pending, which a silent warehouse prolongs.
            self.stop.wait(self.pause)
            self.pause = min(2 * self.pause, CONFIRM_AGAIN_SECONDS)
            return
        self.pause = 0.1
        if data:
            self._start(from_json(Work, data), started)

    def _tag(self, attempt_id: int) -> str:
        """Name the warehouse sessions of an attempt this agent owns."""
        assert self.client.token is not None
        return holder_tag(attempt_holder(attempt_id, sha256_hex(self.client.token.encode())))

    def _cleanup(self, attempt_id: int) -> None:
        """Confirm a prior owned process's queries without ever opening the Engine DB."""
        with self.lock:
            if attempt_id in self.tasks:
                return  # Its process can still send one; the monitor reports once it has ended.
        reason = confirm_promptly(self.config, self._tag(attempt_id))
        try:
            self.client.call(
                ActionName.AGENT_REPORT,
                AgentTask(
                    version=__version__,
                    attempt_id=attempt_id,
                    operation=AgentReport.CANCEL,
                    queries_ended=reason is None,
                    error_message=reason,
                ),
            )
        except EtlCraftError as error:
            # The stop may have completed meanwhile. If not, the next claim names it again.
            logger.info("attempt %d: %s", attempt_id, error)

    def _profile_variables(self) -> dict[str, str]:
        """Keep environment selectors available to the connector loader only."""
        if self.config.source.type != SecretsSource.ENVIRONMENT:
            return {}
        return {
            name: os.environ[name]
            for setting in self.config.settings
            if setting.where.endswith(".Profile")
            and (name := setting.variable) is not None
            and name.startswith("ETL_CRAFT_")
            and name != "ETL_CRAFT_ATTEMPT_OWNER"
            and not is_secret_name(name)
            and name in os.environ
        }

    def _start(self, work: Work, started: float) -> None:
        attempt_id = int(str(work.task["attempt_id"]))
        temporary = tempfile.TemporaryDirectory(prefix=f"etl-craft-agent-{attempt_id}-")
        folder = Path(temporary.name)
        kind = slot_kind(str(work.task["handler"]))
        task = RunningTask(
            attempt_id, kind, folder, temporary, started + work.lease_seconds - FENCE_MARGIN
        )
        params = work.task["task_params"]
        source = (
            "task parameter TASK_TIMEOUT_SECONDS"
            if isinstance(params, dict) and "TASK_TIMEOUT_SECONDS" in params
            else "default Orchestration.Task_timeout_seconds"
        )
        task.timeout_label = (
            f"{work.task['pipeline_code']}.{work.task['task_code']}: "
            f"task exceeded its {work.timeout_seconds}s limit ({source})"
        )
        task.trigger = work.task["handler"] == Handler.RUN_PIPELINE
        task.lease(task.deadline)
        (folder / "output").write_text(
            log.text_line(
                logger.name,
                f"attempt {attempt_id} try {work.task['attempt']} of "
                f"{work.task['pipeline_code']}.{work.task['task_code']}: claimed by agent "
                f"{self.owner} on {self.resources.host} (pool {self.options.pool}, {kind} slot); "
                "starting the task process",
            ),
            encoding="utf-8",
        )
        (folder / "work").write_text(
            json.dumps(
                {
                    "task": work.task,
                    "parent": os.getpid(),
                    "birth": self.birth,
                    "credential": work.credential,
                    "holder_id": work.holder_id,
                    "profiles": self._profile_variables(),
                }
            ),
            encoding="utf-8",
        )
        assert self.config.config_path is not None
        spec = ChildSpec(
            (
                sys.executable,
                "-u",
                "-m",
                "etl_craft.agent.child",
                "--config",
                str(self.config.config_path),
                "--api",
                self.options.api,
                "--attempt-id",
                str(attempt_id),
                "--owner-id",
                self.owner,
                "--work-file",
                str(folder / "work"),
            ),
            timeout_seconds=work.timeout_seconds,
            log_path=folder / "output",
            cwd=self.config.project_dir,
            env=child_environment(),
            track_error_positions=True,
        )
        with self.lock:
            self.tasks[attempt_id] = task
            task.future = self.executor.submit(self._run, task, spec)

    def _run(self, task: RunningTask, spec: ChildSpec) -> ChildResult:
        """Run the task's process, once the one that had its slot before has exited.

        The API frees a slot when it gives up on an attempt or hands a trigger off. That process
        can still run then, and this agent may not know yet that it has to stop it. A task that is
        stopped while it waits starts none.
        """
        while not task.cancel.is_set():
            if self._room(task.kind, task):
                return run_child(
                    spec,
                    tail_bytes=self.config.logs.tail_bytes,
                    cancel=task.cancel,
                    kill_grace_seconds=1,
                    on_started=None if task.trigger else lambda pid: self._started(task, pid),
                )
            self.closed.wait(0.1)
        return ChildResult(spec, -signal.SIGTERM, False, 0.0, "", cancelled=True)

    def _started(self, task: RunningTask, pid: int) -> None:
        """Pin the observed process before its bootstrap can time out."""
        try:
            started = self._report_started(task, pid, process_start(pid), START_SECONDS)
        except ServerError as error:
            task.forced_status = AttemptStatus.FAILED
            task.start_failure = Failure(
                FailureClass.TRANSIENT, type(error.__cause__ or error).__name__
            )
            task.forced_message = (
                f"attempt {task.attempt_id}: agent START report failed ({error}); "
                "the supervisor stopped the child; restore the API and retry the failed attempt"
            )
            task.cancel.set()
        except EtlCraftError as error:
            task.started_reported = True  # Its ending does not repeat a report that was refused.
            self._refused(task, error)
        else:
            pending = task.folder / "starting"
            pending.write_text(json.dumps(started), encoding="utf-8")
            pending.replace(task.folder / "started")

    def _report_started(
        self, task: RunningTask, pid: int, birth: str | None, timeout: float = 5
    ) -> object:
        """Report the observed identity and retain the Engine DB start time."""
        reply = self.client.call(
            ActionName.AGENT_REPORT,
            AgentTask(
                version=__version__,
                attempt_id=task.attempt_id,
                operation=AgentReport.START,
                pid=pid,
                process_start=birth,
            ),
            timeout=timeout,
        )
        task.started_reported = True
        if birth is not None:
            task.child = SampledChild(task.attempt_id, pid, birth)
        return reply.data

    def _heartbeats(self) -> None:
        while not self.closed.is_set():
            try:
                self._renew()
            except ServerError:
                logger.warning("agent API unavailable; existing task lease budgets still apply")
            except EtlCraftError as error:
                self.error = error
                self.stop.set()
            now, pause = time.monotonic(), 1.0 if self.stop.is_set() else 10.0
            for task in self.snapshot():
                if now >= task.deadline:
                    task.fenced = True
                    task.cancel.set()
                elif not task.fenced:  # A lease that was renewed late runs out sooner.
                    pause = min(pause, (task.deadline - now) / 2)
            self.wake.wait(pause)
            self.wake.clear()

    def _renew(self) -> None:
        if self.stop.is_set():
            self.status = AgentStatus.DRAINING
        # A fenced task's process is stopped: once its lease runs out, the run goes on without it.
        tasks = [task for task in self.snapshot() if not task.fenced]
        started = time.monotonic()
        measured = report(self.options.ceilings, self.options.declared)
        measured = replace(measured, samples=sample([t.child for t in tasks if t.child]))
        reply = self.client.call(
            ActionName.AGENT_RENEW,
            AgentRenew(
                version=__version__,
                attempts=tuple(t.attempt_id for t in tasks),
                resources=measured,
                acknowledged_commands=self.commands,
                status=self.status,
            ),
        )
        if not isinstance(reply.data, dict):
            raise ServerError("agent renewal: expected lease budgets; check the API version")
        self.resources = measured
        renewed = reply.data.get("renewed", [])
        cancelled = reply.data.get("cancel", [])
        budget = float(str(reply.data.get("lease_seconds", 0)))
        for task in tasks:
            if task.attempt_id not in renewed:
                task.fenced = True
                task.cancel.set()
            else:
                with self.lock:
                    if self.tasks.get(task.attempt_id) is task:
                        task.lease(started + budget - FENCE_MARGIN)
            if task.attempt_id in cancelled:
                task.forced_status, task.forced_message = (
                    AttemptStatus.CANCELLED,
                    "cancelled by request",
                )
                task.cancel.set()
        acknowledged = []
        commands = reply.data.get("commands", [])
        if isinstance(commands, list):
            for item in commands:
                if not isinstance(item, dict):
                    raise ServerError(
                        "agent command: expected a command document; check the API version"
                    )
                command = AgentCommand(item["command"])
                if command == AgentCommand.STOP:
                    self.stop.set()
                self.status = (
                    AgentStatus.ACTIVE if command == AgentCommand.RESUME else AgentStatus.DRAINING
                )
                acknowledged.append(int(item["command_id"]))
        self.commands = tuple(acknowledged)
        renewal_marker(self.config.host_dir).touch()
        if acknowledged:
            self.wake.set()

    def _monitor(self) -> None:
        while not self.closed.wait(0.1):
            if self.stop.is_set() and self.status == AgentStatus.ACTIVE:
                self.wake.set()  # Report DRAINING now, so the open claim poll takes no new task.
            for task in self.snapshot():
                try:
                    self._advance(task)
                except ServerError:
                    continue  # Tried again on the next pass; the other tasks get their turn first.
                except EtlCraftError as error:
                    if task.unrunnable(error):
                        self.error = error
                        self.stop.set()
                    else:
                        self._refused(task, error)

    def _refused(self, task: RunningTask, error: EtlCraftError) -> None:
        """End only the task whose report the API refused: failed with the reason, or given up.

        A refusal of the agent itself also meets its next renewal, which stops it.
        """
        logger.error("attempt %d: %s", task.attempt_id, error)
        if task.fenced:
            if not task.alive():
                self._forget(task)
        elif task.forced_status is None and not isinstance(error, StaleTransitionError):
            task.forced_status, task.forced_message = AttemptStatus.FAILED, str(error)
        else:
            task.fenced = True
        task.cancel.set()

    def _advance(self, task: RunningTask) -> None:
        future = task.future
        if future is None:
            return
        # A handed-off trigger is no longer renewed, so a renewal can fence it before its
        # process is reaped; its exit is still reported, or recovery would wait for it forever.
        if task.trigger and future.done() and (not task.fenced or task.handed_off()):
            self._complete(task, future.result())
            return
        if task.fenced:
            task.cancel.set()
            if future.done() and self._report_exit(task, future.result()):
                self._forget(task)
            return
        if task.trigger:
            return
        if task.pending:
            self._upload_log(task)
        output = task.folder / "output"
        if not task.decoded and output.is_file():
            with output.open("rb") as stream:
                stream.seek(task.read_offset)
                data = stream.read(16384)
            if data:
                task.read_offset += len(data)
                task.pending = task.decoder.decode(data)
                return
        if not future.done():
            return
        if not task.decoded:
            task.pending = task.decoder.decode(b"", final=True)
            task.decoded = True
            if task.pending:
                return
        self._complete(task, future.result())

    def _stopping(self, task: RunningTask) -> Question[str | None] | None:
        """Ask once whether the task's statements have ended; ``None`` when none can run on."""
        if task.stopping is None and not task.trigger and not process_local_queries(self.config):
            task.stopping = ask_confirmation(
                self.config, self._tag(task.attempt_id), observed=task.queries_found.set
            )
        return task.stopping

    def _asking(self, task: RunningTask) -> bool:
        """Whether to serve the other tasks until the warehouse has answered."""
        question = self._stopping(task)
        return question is not None and question.awaited()

    def _still_running(self, task: RunningTask) -> str | None:
        """Why the task's statements may still run; ``None`` once none does."""
        question = self._stopping(task)
        reason = None if question is None else pending_reason(question)
        if reason is not None:
            task.stopping = None  # The next try asks again.
        return reason

    def _report_exit(self, task: RunningTask, outcome: ChildResult) -> bool:
        """Report that nothing of a fenced task runs any more: its run and readers wait for that.

        Without a PID its process never started.
        """
        if outcome.pid is not None and outcome.process_start is None:
            return True
        if time.monotonic() < task.exit_retry_at or self._asking(task):
            return False
        reply = self.client.call(
            ActionName.AGENT_REPORT,
            AgentTask(
                version=__version__,
                attempt_id=task.attempt_id,
                operation=AgentReport.EXITED,
                pid=outcome.pid,
                process_start=outcome.process_start,
                queries_ended=self._still_running(task) is None,
            ),
        )
        if isinstance(reply.data, dict) and reply.data.get("pending"):
            task.exit_retry_at = time.monotonic() + CONFIRM_AGAIN_SECONDS
            return False
        return True

    def _upload_log(self, task: RunningTask) -> None:
        try:
            receipt = self.client.call(
                ActionName.AGENT_LOG,
                AgentLog(
                    version=__version__,
                    attempt_id=task.attempt_id,
                    sequence=task.sequence,
                    content=task.pending,
                ),
            )
        except EtlCraftError as error:
            task.positions_preserved = False
            if not isinstance(error, ServerError):  # Refused, so the log ends here.
                task.pending, task.decoded = "", True
            raise
        if "\ufffd" in task.pending or receipt.data == {"log_redacted": True}:
            task.positions_preserved = False
        fault_point("agent.after_log_upload")
        task.sequence += 1
        task.pending = ""

    def _complete(self, task: RunningTask, outcome: ChildResult) -> None:
        """Keep a pending cancellation owned until its queries are confirmed stopped."""
        if task.handed_off():
            self._observe_trigger_exit(task, outcome)
        elif (
            time.monotonic() < task.exit_retry_at
            or self._asking(task)
            or not self._finish(task, outcome)
        ):
            return
        self._forget(task)

    def _finish(self, task: RunningTask, outcome: ChildResult) -> bool:
        result = task.result()
        if not task.trigger and not task.started_reported and outcome.pid is not None:
            task.started_reported = True  # Repeated once: the API takes the ending without it too.
            self._report_started(task, outcome.pid, outcome.process_start)
        if result is None:
            ending = AgentTask(
                version=__version__,
                attempt_id=task.attempt_id,
                operation=AgentReport.END,
                status=AttemptStatus.FAILED,
                exit_code=outcome.returncode,
                error_message=f"agent task process exited {outcome.returncode}; inspect its log",
            )
        else:
            ending = from_json(AgentTask, result)
        if (
            outcome.returncode == -signal.SIGKILL
            and not outcome.cancelled
            and not outcome.timed_out
            and task.forced_status is None
        ):
            ending = self._killed_task(task, ending)
        if outcome.timed_out:
            ending = replace(ending, status=AttemptStatus.TIMED_OUT)
        if task.forced_status is not None:
            ending = replace(ending, status=task.forced_status, error_message=task.forced_message)
        if task.start_failure is not None:
            ending = replace(ending, failure=task.start_failure, error_anchors=None)
        reason = self._still_running(task)
        if outcome.timed_out:
            ending = task.timed_out(self.config, ending, self._tag(task.attempt_id), reason)
        if reason and ending.status == AttemptStatus.CANCELLED:
            self.client.call(
                ActionName.AGENT_REPORT,
                AgentTask(
                    version=__version__,
                    attempt_id=task.attempt_id,
                    operation=AgentReport.CANCEL,
                    pid=outcome.pid,
                    process_start=outcome.process_start,
                    error_message=reason,
                    peak_rss_bytes=outcome.peak_rss_bytes,
                    cpu_seconds=outcome.cpu_seconds,
                ),
            )
            task.exit_retry_at = time.monotonic() + CONFIRM_AGAIN_SECONDS
            return False
        anchors = ending.error_anchors
        if anchors is not None and task.positions_preserved:
            anchors = replace(
                anchors,
                first_position=outcome.first_error_position,
                last_position=outcome.last_error_position,
            )
        ending = replace(
            ending,
            error_anchors=anchors,
            queries_ended=reason is None,
            pid=outcome.pid,
            process_start=outcome.process_start,
            peak_rss_bytes=outcome.peak_rss_bytes,
            cpu_seconds=outcome.cpu_seconds,
        )
        self.client.call(ActionName.AGENT_REPORT, ending)
        return True

    def _observe_trigger_exit(self, task: RunningTask, outcome: ChildResult) -> None:
        """Report the reaped trigger process after its child run has already been admitted."""
        self.client.call(
            ActionName.AGENT_REPORT,
            AgentTask(
                version=__version__,
                attempt_id=task.attempt_id,
                operation=AgentReport.END,
                status=AttemptStatus.SUCCESS,
                pid=outcome.pid,
                process_start=outcome.process_start,
                queries_ended=True,
                peak_rss_bytes=outcome.peak_rss_bytes,
                cpu_seconds=outcome.cpu_seconds,
            ),
        )

    def _killed_task(self, task: RunningTask, ending: AgentTask) -> AgentTask:
        """SIGKILL includes container OOM; retain the limit and explicit slot setting."""
        limit = discover().memory
        message = (
            f"agent {self.resources.host} task process killed by SIGKILL (possible container OOM); "
            f"container memory limit {(limit.value or 0) / MIB:.0f} MB ({limit.source}); "
            "Orchestration.Local_python_slots/--python-slots="
            f"{self.options.ceilings.python_slots}; "
            "lower the slot setting or task memory use, or raise the container memory limit "
            "before explicitly recovering the failed attempt"
        )
        if not task.trigger:  # Its log is not uploaded: the attempt may have been handed off.
            self.client.call(
                ActionName.AGENT_LOG,
                AgentLog(
                    version=__version__,
                    attempt_id=task.attempt_id,
                    sequence=task.sequence,
                    content=message + "\n",
                ),
            )
            task.sequence += 1
        return replace(
            ending,
            status=AttemptStatus.FAILED,
            exit_code=-signal.SIGKILL,
            error_message=message,
            failure=Failure(FailureClass.PERMANENT, "SIGKILL"),
        )

    def _forget(self, task: RunningTask) -> None:
        with self.lock:
            self.tasks.pop(task.attempt_id, None)
            task.temporary.cleanup()
