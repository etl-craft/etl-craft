"""One claimed task as its agent supervises it: the process, its lease and its ending."""

from __future__ import annotations

import codecs
import json
import tempfile
import threading
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from pathlib import Path

from etl_craft.agent.samples import SampledChild
from etl_craft.config import ConnectorConfig
from etl_craft.core.enums import AttemptStatus, SlotKind
from etl_craft.core.failures import Failure
from etl_craft.execution.control_flow import process_local_queries
from etl_craft.execution.processes import ChildResult
from etl_craft.services.operations.agent_models import AgentTask
from etl_craft.warehouse.questions import Question


@dataclass
class RunningTask:
    """Local process supervision and upload progress; durable ownership remains in the API."""

    attempt_id: int
    kind: SlotKind
    folder: Path
    temporary: tempfile.TemporaryDirectory[str]
    deadline: float
    cancel: threading.Event = field(default_factory=threading.Event)
    future: Future[ChildResult] | None = None
    sequence: int = 0
    read_offset: int = 0
    pending: str = ""
    positions_preserved: bool = True
    decoder: codecs.IncrementalDecoder = field(
        default_factory=lambda: codecs.getincrementaldecoder("utf-8")("replace")
    )
    forced_status: AttemptStatus | None = None
    start_failure: Failure | None = None
    forced_message: str | None = None
    fenced: bool = False
    exit_retry_at: float = 0.0
    trigger: bool = False
    decoded: bool = False
    started_reported: bool = False
    timeout_label: str = ""
    child: SampledChild | None = None
    stopping: Question[str | None] | None = None
    """Asks the warehouse whether the task's statements have ended."""
    queries_found: threading.Event = field(default_factory=threading.Event)

    def alive(self) -> bool:
        """Whether its process still runs, or is about to start."""
        return self.future is not None and not self.future.done()

    def unrunnable(self, error: Exception) -> bool:
        """Whether ``error`` says that this host could not run its process."""
        return self.future is not None and self.future.done() and self.future.exception() is error

    def lease(self, deadline: float) -> None:
        """Publish a conservative monotonic deadline before the task's existing one expires."""
        self.deadline = deadline
        pending = self.folder / "lease.new"
        pending.write_text(str(deadline), encoding="utf-8")
        pending.replace(self.folder / "lease")

    def result(self) -> object:
        """Read the ending that the process wrote, if it could."""
        path = self.folder / "result"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None

    def handed_off(self) -> bool:
        """Whether the API has admitted a trigger's child run, which goes on without it."""
        result = self.result()
        return isinstance(result, dict) and bool(result.get("trigger"))

    def timed_out(
        self, config: ConnectorConfig, ending: AgentTask, tag: str, reason: str | None
    ) -> AgentTask:
        """Name the limit in the ending, and what became of the statements under ``tag``."""
        if reason:
            queries = reason
        elif config.warehouse is None:
            queries = "no warehouse queries to cancel"
        elif process_local_queries(config):
            queries = "any embedded warehouse query ended with the task process"
        elif self.queries_found.is_set() or (self.folder / "warehouse-queries").exists():
            queries = f"in-flight warehouse queries cancelled for session {tag}"
        else:
            queries = f"no in-flight warehouse queries found for session {tag}"
        message = (
            f"{self.timeout_label}; {queries}; "
            "check the warehouse, or raise the limit if the work is legitimately long"
        )
        if self.forced_status is None:
            details = "\n".join(part for part in (ending.task_log, message) if part)
            ending = replace(ending, error_message=message, task_log=details)
        return ending
