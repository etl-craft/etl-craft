"""Immutable operation documents with canonical execution identities."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import StrEnum
from typing import Any, ClassVar

from etl_craft.core.business_rules import RuleObservation
from etl_craft.core.enums import (
    AttemptStatus,
    EndingEvidenceKind,
    FailureClass,
    RunStatus,
    SlaStatus,
    TriggerKind,
    WaitKind,
)
from etl_craft.core.enums_positions import HeldPositionKind, HeldPositionsState
from etl_craft.core.enums_timeline import TimelineKind, WaitOutcome
from etl_craft.core.error_anchors import ErrorEvent
from etl_craft.core.load_rules import LoadRuleCount
from etl_craft.engine.repository.intervention_rows import Intervention
from etl_craft.engine.repository.pauses import Pause, Resume
from etl_craft.engine.standing_pauses import TaskPause
from etl_craft.services.operations.alert_history import AlertDelivery


@dataclass(frozen=True)
class HeldPositionView:
    """A source position a ``COMMIT_POSITIONS=RUN`` task reached, held against its run."""

    task_code: str
    kind: HeldPositionKind
    value: str | None
    """The offset value, event key or event file; ``None`` for a ``NULL`` offset."""
    offset_type: str | None
    held_at: datetime


@dataclass(frozen=True)
class TimelineSegment:
    """One recorded interval of a run: a queue wait, a gate or event wait, or an execution."""

    task_code: str | None
    """The task, or ``None`` for the pipeline's own dependency gate."""
    kind: TimelineKind
    started_at: datetime
    ended_at: datetime | None
    """``None`` while open, or for an ``ENDED`` wait that stopped with its run."""
    outcome: AttemptStatus | WaitOutcome
    attempt_number: int | None = None
    deadline: datetime | None = None


@dataclass(frozen=True)
class GateWaitView:
    """A persisted dependency or event wait."""

    task_id: int | None
    first_check_at: datetime
    next_check_at: datetime | None
    looks: int
    wait_until: datetime | None
    wait_kind: WaitKind = WaitKind.DEPENDENCY
    probe_error: str | None = None
    task_code: str | None = None


@dataclass(frozen=True)
class RunView:
    """A stored pipeline run, selected by its exact identity."""

    SCHEMA: ClassVar[str] = "etl-craft/run/1"
    pipeline_id: int
    pipeline_code: str
    pipeline_run_id: int
    run_key: str
    trigger_kind: TriggerKind
    run_date: date | None
    status: RunStatus
    start_date: datetime | None
    end_date: datetime | None
    sla_status: SlaStatus | None
    backfill: bool
    started_by: str | None
    started_by_kind: str | None
    ended_by: str | None
    ended_by_kind: str | None
    selected_task_ids: tuple[int, ...] | None = None
    ignore_dependencies: bool = False
    exclusive_run: bool = True
    triggered_by_task_run_id: int | None = None
    parent_run_id: int | None = None
    child_run_ids: tuple[int, ...] = ()
    bundle_id: str | None = None
    metadata_version: str | None = None
    run_label: str = ""
    """Pipeline, UTC start to the second and run id, fixed when the run is created."""
    newer_metadata_available: bool = False
    full_refresh: bool = False
    """A one-time full refresh: its incremental tasks read everything again."""
    item_progress: str | None = None
    rules: tuple[RuleObservation, ...] = ()
    waited_seconds: float = 0.0
    """Time the run spent in event waits."""
    pending_waits: tuple[GateWaitView, ...] = ()
    active_seconds: float | None = None
    """Time at least one attempt ran: the run's duration, without idle gaps or overlaps."""
    scheduled_for: datetime | None = None
    """UTC schedule tick for ``SCHEDULE`` runs; ``None`` for manual and backfill runs."""

    triggered_by_task_run_label: str = ""
    parent_run_label: str = ""
    child_run_labels: tuple[str, ...] = ()
    parameter_overrides: dict[str, dict[str, str]] | None = None
    timeline: tuple[TimelineSegment, ...] = ()
    """Recorded queue, wait and execution intervals; filled only by the single-run read."""
    held_positions: tuple[HeldPositionView, ...] = ()
    """Source positions held against the run; filled only by the single-run read."""
    positions_state: HeldPositionsState | None = None
    """Whether the held positions are still held, committed or not committed; ``None`` without."""


class AnchorState(StrEnum):
    """Availability of a location in the canonical attempt log."""

    LIVE = "LIVE"
    ARCHIVED = "ARCHIVED"
    EXPIRED = "EXPIRED"
    READ_FAILED = "READ_FAILED"
    MISSING = "MISSING"


@dataclass(frozen=True)
class AttemptError:
    """A recorded error and its location when the log is available."""

    event: ErrorEvent
    offset: int | None
    line: int | None
    state: AnchorState | None = None
    text: str | None = None
    message: str | None = None


@dataclass(frozen=True)
class AttemptView:
    """An attempt's stored outcome and ownership, beneath its task run."""

    SCHEMA: ClassVar[str] = "etl-craft/attempt/1"
    pipeline_id: int
    pipeline_run_id: int
    task_id: int
    task_run_id: int
    attempt_id: int
    attempt_number: int
    status: AttemptStatus
    owner_id: str | None
    lease_expires_at: datetime | None
    heartbeat_at: datetime | None
    queued_at: datetime | None
    claimed_at: datetime | None
    started_at: datetime | None
    ended_at: datetime | None
    host: str | None
    pid: int | None
    process_start: str | None
    exit_code: int | None
    source_count: int | None
    insert_count: int | None
    update_count: int | None
    delete_count: int | None
    rows_written: int | None
    reject_count: int | None
    duplicate_count: int | None
    watermark_from: str | None
    watermark_to: str | None
    error_message: str | None
    log_path: str | None
    requested_by: str | None
    requested_by_kind: str | None
    not_before: datetime | None
    retryable: bool
    failure_class: FailureClass | None = None
    failure_source: str | None = None
    failure_code: str | None = None
    peak_rss_bytes: int | None = None
    cpu_seconds: float | None = None
    first_error: AttemptError | None = None
    last_error: AttemptError | None = None
    first_error_message: str | None = None
    retry_on: str | None = None
    retry_reason: str | None = None
    item_progress: str | None = None

    process_evidence_kind: EndingEvidenceKind | None = None
    process_evidence_actor: str | None = None
    process_evidence_reason: str | None = None
    process_evidence_checks: str | None = None
    query_evidence_kind: EndingEvidenceKind | None = None
    query_evidence_actor: str | None = None
    query_evidence_reason: str | None = None
    query_evidence_checks: str | None = None

    run_label: str = ""
    task_run_label: str = ""
    load_rule_counts: tuple[LoadRuleCount, ...] = ()


@dataclass(frozen=True)
class MetricMedian:
    """A cohort metric and the number of recorded observations used for it."""

    median: float | None
    sample_size: int


@dataclass(frozen=True)
class TaskRunView:
    """A stored task summary and its ordered attempts; a skipped task may have none."""

    SCHEMA: ClassVar[str] = "etl-craft/task-run/1"
    pipeline_id: int
    pipeline_run_id: int
    task_id: int
    task_code: str
    task_run_id: int
    status: RunStatus
    start_date: datetime | None
    end_date: datetime | None
    attempt_count: int
    source_count: int | None
    insert_count: int | None
    update_count: int | None
    delete_count: int | None
    rows_written: int | None
    reject_count: int | None
    duplicate_count: int | None
    watermark_from: str | None
    watermark_to: str | None
    error_message: str | None
    attempts: tuple[AttemptView, ...]
    child_run_ids: tuple[int, ...] = ()
    item_progress: str | None = None
    rules: tuple[RuleObservation, ...] = ()

    standing_pause: TaskPause | None = None
    task_run_label: str = ""
    """Pipeline, task, UTC start to the second and task run id; an attempt adds its number."""

    run_label: str = ""
    child_run_labels: tuple[str, ...] = ()
    load_rule_counts: tuple[LoadRuleCount, ...] = ()


@dataclass(frozen=True)
class RecentRun:
    """One of a pipeline's newest runs, as a status mark in lists."""

    pipeline_run_id: int
    status: RunStatus
    sla_status: SlaStatus | None
    start_date: datetime | None = None
    end_date: datetime | None = None
    active_seconds: float | None = None

    run_label: str = ""


@dataclass(frozen=True)
class PipelineView:
    """An active pipeline definition, its open pause, next scheduled run and newest runs.

    ``next_run`` is the controller's next running tick after now, with calendars applied;
    ``schedule_problem`` names why there is none for a scheduled pipeline that is not paused.
    """

    SCHEMA: ClassVar[str] = "etl-craft/pipeline/1"
    pipeline_id: int
    pipeline_code: str
    pipeline_name: str
    refresh_type: str
    run_schedule: str | None
    sla_in_hours: float | None
    paused: Pause | None
    tags: tuple[str, ...] = ()
    task_pauses: tuple[TaskPause, ...] = ()
    resumes: tuple[Resume, ...] = ()
    next_run: datetime | None = None
    schedule_problem: str | None = None
    recent_runs: tuple[RecentRun, ...] = ()
    auto_restart_condition: str = "SCHEDULE"
    """What may start the pipeline on its own: its schedule, or a run ending in a listed status."""
    restart_note: str | None = None
    """The condition in words when it adds to or replaces the schedule; ``None`` otherwise."""
    description: str | None = None
    """The pipeline's ``DESCRIPTION``: what it does, shown beside its tasks' documentation."""

    latest_whole_run: RecentRun | None = None
    starts_on_upload: bool = False
    waits_for_events: bool = False
    alert_deliveries: tuple[AlertDelivery, ...] = ()
    depends_on: tuple[tuple[str, str], ...] = ()
    start_condition: str | None = None


@dataclass(frozen=True)
class OperationResult:
    """The call's outcome, separate from its stored pipeline and task states.

    A successful mark of FAILED has status SUCCESS here and FAILED in its run or task.
    A call that starts nothing has no invented run or task identity.
    """

    SCHEMA: ClassVar[str] = "etl-craft/operation/1"
    status: RunStatus
    message: str
    pipeline_id: int
    pipeline_code: str
    run: RunView | None = None
    task: TaskRunView | None = None
    pipeline: PipelineView | None = None
    waiting: bool = False


@dataclass(frozen=True)
class BackfillView:
    """Every date's outcome and the outcome that stopped a backfill, if any."""

    SCHEMA: ClassVar[str] = "etl-craft/backfill/1"
    pipeline_id: int
    pipeline_code: str
    first: date
    last: date
    status: RunStatus
    message: str
    runs: tuple[OperationResult, ...]
    stopped: OperationResult | None


@dataclass(frozen=True)
class PipelineListView:
    """Active pipelines in code order."""

    SCHEMA: ClassVar[str] = "etl-craft/pipeline-list/1"
    pipelines: tuple[PipelineView, ...]


@dataclass(frozen=True)
class GraphView:
    """A pipeline's static waves and dependency edges."""

    SCHEMA: ClassVar[str] = "etl-craft/graph/1"
    pipeline_id: int
    pipeline_code: str
    waves: tuple[tuple[str, ...], ...]
    conditional: tuple[str, ...]
    depends_on: Mapping[str, tuple[tuple[str, str], ...]]
    pipeline_dependencies: tuple[tuple[str, str], ...]

    task_pauses: tuple[TaskPause, ...] = ()
    kinds: Mapping[str, Mapping[str, str | None]] | None = None
    """Each task's ``handler`` and ``detail`` (its SQL action or script kind), for its icon."""


@dataclass(frozen=True)
class StepView:
    """A configured task and its identity under the selected run, if it ran."""

    SCHEMA: ClassVar[str] = "etl-craft/step/1"
    pipeline_id: int
    pipeline_run_id: int
    task_id: int
    task_code: str
    task_run_id: int | None
    task_type: str
    handler: str
    run_condition: str | None
    parameters: Mapping[str, str]
    status: RunStatus | None

    run_label: str = ""
    task_run_label: str = ""
    load_rule_counts: tuple[LoadRuleCount, ...] = ()


@dataclass(frozen=True)
class StepsView:
    """Configured tasks under one explicitly selected pipeline run."""

    SCHEMA: ClassVar[str] = "etl-craft/steps/1"
    pipeline_id: int
    pipeline_run_id: int
    steps: tuple[StepView, ...]

    run_label: str = ""


@dataclass(frozen=True)
class StepSource:
    """Deployed source with its immutable definition identity and display boundary."""

    version: str
    file: str | None
    text: str | None
    truncated_at_bytes: int | None
    problem: str | None = None
    """Why deployed source is withheld (``Docs_site.Show_code`` off), or ``None``."""


@dataclass(frozen=True)
class StepsWithSource(StepsView):
    """The steps document when the caller opts in to one task's deployed source."""

    SCHEMA: ClassVar[str] = "etl-craft/steps-source/1"
    source: StepSource | None = None


@dataclass(frozen=True)
class GridCell:
    """One task's execution summary for the pipeline grid."""

    task_code: str
    task_run_id: int
    pipeline_run_id: int
    status: RunStatus
    attempt_count: int
    attempt_id: int | None
    start_date: datetime | None
    end_date: datetime | None
    task_run_label: str
    items_total: int = 0
    """Work items a fan-out task run recorded (0 for a task without items)."""
    items_failed: int = 0
    items: dict[str, str] = field(default_factory=dict)
    """Each work item's latest status, by item key (empty for a task without items)."""


@dataclass(frozen=True)
class HistoryView:
    """Bounded run or task history and the interventions on the runs shown."""

    SCHEMA: ClassVar[str] = "etl-craft/history/1"
    pipeline_id: int | None
    pipeline_code: str | None
    task_code: str | None
    entries: tuple[RunView | TaskRunView, ...]
    changes: tuple[Intervention, ...]
    before: int | None = None
    rules: tuple[RuleObservation, ...] = ()
    cells: tuple[GridCell, ...] = ()
    extra_run: RunView | None = None
    task_order: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReconciliationView:
    """Exact attempt and run identities fenced or released by this call."""

    SCHEMA: ClassVar[str] = "etl-craft/reconciliation/1"
    lost_attempt_ids: tuple[int, ...]
    released_pipeline_run_ids: tuple[int, ...]
    message: str

    released_pipeline_run_labels: tuple[str, ...] = ()


@dataclass(frozen=True)
class ActionView:
    """A complete command request, independent of its flow's later outcome."""

    SCHEMA: ClassVar[str] = "etl-craft/action/1"
    action_id: int
    pipeline_id: int | None
    task_id: int | None
    at: datetime
    actor: str
    kind: str
    command: str
    outcome: str
    arguments: Mapping[str, Any]
    pipeline_run_id: int | None = None
    run_label: str = ""


@dataclass(frozen=True)
class MetadataChangeView:
    """A metadata edit, including the captured identities of deleted objects."""

    SCHEMA: ClassVar[str] = "etl-craft/metadata-change/1"
    change_id: int
    at: datetime
    actor: str
    kind: str
    table_name: str
    row_key: Any
    operation: str
    before_json: Mapping[str, Any] | None
    after_json: Mapping[str, Any] | None
    migration: str | None


@dataclass(frozen=True)
class AuditView:
    """Command requests and metadata changes in their audit order."""

    SCHEMA: ClassVar[str] = "etl-craft/audit/1"
    actions: tuple[ActionView, ...]
    changes: tuple[MetadataChangeView, ...]
    resumes: tuple[Resume, ...] = ()


@dataclass(frozen=True)
class Health:
    """The process answers its health probe."""

    SCHEMA: ClassVar[str] = "etl-craft/health/1"
    status: str = "ok"
