"""Shared task-store protocol and immutable state types."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from etl_craft.core.enums import RunStatus, YesNo
from etl_craft.core.items import ItemStore
from etl_craft.core.landing import DeclaredColumn, LandingContract
from etl_craft.core.load_rules import LoadRule
from etl_craft.core.ownership import ResourceLocker, attempt_holder
from etl_craft.core.protection import (
    ProtectionCandidates,
    ProtectionMatches,
    ProtectionPage,
    ProtectionReport,
)
from etl_craft.core.uploads import UploadFile
from etl_craft.engine.event_files import AdmittedFile
from etl_craft.engine.repository.business_rules import BusinessRule, RuleRunBinding
from etl_craft.engine.repository.offsets import StoredOffset
from etl_craft.engine.repository.tasks import TargetTask
from etl_craft.engine.timestamp_windows import TimestampWindow, WindowDefinition


@dataclass(frozen=True)
class TaskIdentity:
    """The exact run and attempt a caller may read and change."""

    pipeline_id: int
    task_id: int
    pipeline_run_id: int
    task_run_id: int
    attempt_id: int | None
    owner: str | None
    credential_digest: str | None = None

    @property
    def holder_id(self) -> str:
        """Use the credential namespace for agents and the process owner for local attempts."""
        assert self.attempt_id is not None
        return attempt_holder(self.attempt_id, self.credential_digest or self.owner or "")


@dataclass(frozen=True)
class TaskState:
    """A task's metadata, checkpoint and related writers at the time of the read."""

    offset: StoredOffset | None
    rules: tuple[BusinessRule, ...]
    peers: tuple[TargetTask, ...]
    peer_statuses: dict[str, str | None]
    merge_conflict: str | None
    target: str | None = None
    contract: TargetState | None = None
    rule_flags: dict[str, tuple[str, ...]] = field(default_factory=dict)
    since_run_id: int = 0
    """For ``SINCE_LAST_SUCCESS``: the last run whose rows the task is done with; 0: none."""
    landing: LandingContract | None = None
    declared: tuple[DeclaredColumn, ...] = ()
    """For ``SETUP_TABLE``: the target's active contract columns (name, type, nullable)."""
    managed_targets: tuple[tuple[str, str, str], ...] = ()
    """For ``SQL_SCRIPT``: active managed SQL ``(target_object, task_label, sql_action)``."""
    load_rules: tuple[LoadRule, ...] = ()
    """Active ``CFG_LOAD_RULES`` rows for this task."""


@dataclass(frozen=True)
class TargetState:
    """Published state is read under the same lock as the warehouse mutation."""

    hash_version: int | None
    view_statement: str | None


@dataclass(frozen=True)
class TargetPublication:
    """State to publish only after the corresponding warehouse transaction committed."""

    target: str
    hash_version: int | None = None
    clear_hash: bool = False
    view_statement: str | None = None


@dataclass(frozen=True)
class RuleEnding:
    """One rule's keys and ending commit together under its task attempt."""

    rule_id: int
    rule_run_id: int
    status: RunStatus
    failing_keys: tuple[str, ...] = ()
    passing_keys: tuple[str, ...] = ()
    passed: YesNo | None = None
    observed: str | None = None
    detail: str | None = None


class TaskStore(ResourceLocker, ItemStore, Protocol):
    """The local and HTTP task backends expose the same bounded operations."""

    def protection_match(self, target: str, candidates: ProtectionCandidates) -> ProtectionMatches:
        """Compare bounded candidates only for this target's pending deletion recovery."""

    def protection_read(self, target: str, cursor: int = 0) -> ProtectionPage:
        """Read a bounded page under the same admitted-target ownership fence."""

    def protection_event(self, target: str, report: ProtectionReport) -> str:
        """Append an intent or idempotent outcome through the common event service."""

    def scratch_leftovers(self, target: str) -> tuple[str, ...]:
        """List recorded scratch leftovers for this target that have not yet been dropped."""

    def record_scratch_leftover(
        self,
        target: str,
        scratch_object: str,
        *,
        dropped: bool = False,
        error_message: str | None = None,
    ) -> None:
        """Record a scratch table left behind on failure or later dropped on cleanup."""

    def upload_files(self) -> tuple[UploadFile, ...]:
        """Read and verify the admitted files before exposing them to a script."""

    def validation_result(self, upload_id: int, reason: str | None) -> None:
        """Record this validator's decision for one admitted file."""

    def event_file_candidates(self, wait_code: str) -> tuple[AdmittedFile, ...]:
        """List the files the named wait admitted in this run, with any recorded identity."""

    def event_file_result(
        self, wait_code: str, path: str, digest: tuple[str, int], reason: str | None
    ) -> None:
        """Record this validator's decision on one file its wait admitted in this run."""

    def state(self, sql_action: str | None = None) -> TaskState:
        """Read this task's metadata and recorded checkpoints."""

    def target(self, target: str) -> TargetState:
        """Read a target's published state under its resource ownership."""

    def publish(self, publication: TargetPublication) -> None:
        """Publish the warehouse commit's hash or view contract."""

    def watermark(self, start: str, end: str) -> None:
        """Record a staged range without advancing its checkpoint."""

    def window(self, definition: WindowDefinition) -> TimestampWindow:
        """Admit one retry-stable timestamp window before executing SQL."""

    def begin_rule(self, rule_id: int) -> RuleRunBinding:
        """Bind a rule to this task run, retaining a successful result on retry."""

    def rule_keys(self, rule_id: int) -> set[str]:
        """Read a rule's currently active flagged keys."""

    def end_rule(self, ending: RuleEnding) -> None:
        """Record a rule's flags and ending together."""
