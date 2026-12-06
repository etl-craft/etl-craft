"""Each action's request, validated before any resource is opened.

Messages name request fields in backticks (`task_code`); the CLI shows each as its flag and the
HTTP API returns it as it is.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import date, datetime
from typing import TYPE_CHECKING, Any, ClassVar

from etl_craft.core.enums import (
    DEFINITION_CONTROLS,
    MARKABLE_STATUSES,
    ActiveRuns,
    ControlAction,
    FailureClass,
    LineageDirection,
    PositionKind,
    ResumeChoice,
    RunStatus,
)
from etl_craft.core.enums_logs import LogSeverity, LogWindow
from etl_craft.core.enums_monitor import MonitorBucket
from etl_craft.core.errors import UsageError
from etl_craft.core.governance import reason_text
from etl_craft.core.tags import TAG_RULE, valid_tag
from etl_craft.engine.runlog import RunSelector

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

MAX_REASON = 4096
"""The longest reason an intervention records."""


def arguments(request: DataclassInstance) -> dict[str, Any]:
    """Return a request's fields for its audit row; the audit masks secret names."""
    from etl_craft.core.redaction import mask, registering

    private = [
        getattr(request, f.name) for f in fields(request) if not f.metadata.get("audit", True)
    ]
    with registering(*(value for value in private if isinstance(value, str))):
        result = {
            f.name: getattr(request, f.name)
            if f.metadata.get("audit", True)
            else "[content omitted]"
            for f in fields(request)
        }
        return {name: mask(value) for name, value in result.items()}


def require_text(name: str, value: str | None, *, limit: int | None = None) -> None:
    """Refuse a missing or blank text field, or one longer than ``limit``."""
    if value is None or not value.strip():
        raise UsageError(f"`{name}` is required and must not be blank")
    if limit is not None and len(value) > limit:
        raise UsageError(f"`{name}` has {len(value)} characters; give at most {limit}")


def optional_text(name: str, value: str | None) -> None:
    """Refuse a given text field that is blank."""
    if value is not None and not value.strip():
        raise UsageError(f"`{name}` must not be blank when given")


class InternalRequest:
    """A request the engine makes for its own work, authorized by the action that makes it.

    Interfaces parse only an action's declared request type, so no caller can send one.
    """


@dataclass(frozen=True, kw_only=True)
class Request:
    """Every action's request: keyword fields, validated when built.

    The HTTP API refuses fields a request does not define; pydantic reads this setting.
    """

    __pydantic_config__: ClassVar[dict[str, str]] = {"extra": "forbid"}
    MAX_BODY_BYTES: ClassVar[int | None] = None


@dataclass(frozen=True, kw_only=True)
class NoInput(Request):
    """An action that takes no input."""


@dataclass(frozen=True, kw_only=True)
class TagFilter(Request):
    """Active pipelines carrying every requested tag; an unknown tag matches nothing."""

    tag: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Refuse malformed filters at every interface boundary."""
        if not isinstance(self.tag, (tuple, list)):
            raise UsageError(
                f"`tag`={self.tag!r}; expected a list of tags; give a sequence of exact tags"
            )
        object.__setattr__(self, "tag", tuple(self.tag))
        for value in self.tag:
            if not valid_tag(value):
                raise UsageError(
                    f"`tag`={value!r}; expected {TAG_RULE}; replace or remove this filter"
                )


@dataclass(frozen=True, kw_only=True)
class RunIdentity(Request):
    """Shared exact run identity for read selections and execution requests."""

    run_id: int | str | None = None
    run_key: str | None = None

    def __post_init__(self) -> None:
        """Refuse conflicting or malformed identities."""
        RunSelector(None if isinstance(self.run_id, str) else self.run_id, self.run_key)
        if isinstance(self.run_id, str):
            require_text("run_id", self.run_id, limit=512)
            if self.run_key is not None:
                raise UsageError("choose `run_id` or `run_key`, not both")

    @property
    def selector(self) -> RunSelector:
        """Select the exact run, or the single non-terminal whole-pipeline run."""
        assert not isinstance(self.run_id, str), "run identity must be resolved before execution"
        return RunSelector(self.run_id, self.run_key)


@dataclass(frozen=True, kw_only=True)
class RunFilter(TagFilter, RunIdentity):
    """One selected run, or non-terminal runs across the matching active pipelines."""

    pipeline_code: str | None = None

    def __post_init__(self) -> None:
        """Keep explicit run identities scoped to their pipeline."""
        super().__post_init__()
        RunIdentity.__post_init__(self)
        optional_text("pipeline_code", self.pipeline_code)
        if self.pipeline_code is None and self.run_key is not None:
            raise UsageError("`run_key` needs `pipeline_code`; select its exact pipeline")


@dataclass(frozen=True, kw_only=True)
class PipelineInput(Request):
    """One pipeline, by code."""

    pipeline_code: str

    def __post_init__(self) -> None:
        """Refuse a blank code before looking it up."""
        require_text("pipeline_code", self.pipeline_code)


@dataclass(frozen=True, kw_only=True)
class RunSelection(RunIdentity):
    """One pipeline's selected run; execution requests never accept a tag selection."""

    pipeline_code: str

    def __post_init__(self) -> None:
        """Refuse a blank code as well as invalid run identities."""
        super().__post_init__()
        require_text("pipeline_code", self.pipeline_code)


@dataclass(frozen=True, kw_only=True)
class TaskSelection(RunSelection):
    """One task of a pipeline under its selected run."""

    task_code: str

    def __post_init__(self) -> None:
        """Refuse a blank task code as well."""
        super().__post_init__()
        require_text("task_code", self.task_code)


@dataclass(frozen=True, kw_only=True)
class StepsInput(RunSelection):
    """Inspect a run's steps, optionally including the deployed source of one task."""

    source_task: str | None = None

    def __post_init__(self) -> None:
        """Require an exact run when requesting its deployed source."""
        super().__post_init__()
        optional_text("source_task", self.source_task)
        if self.source_task is not None and self.run_id is None and self.run_key is None:
            raise UsageError("`source_task` needs `run_id` or `run_key`; select the exact run")


@dataclass(frozen=True, kw_only=True)
class CapabilitiesInput(RunIdentity):
    """Inspect run controls, or the actions on a pipeline or project."""

    pipeline_code: str | None = None
    task_code: str | None = None
    definition: bool = False
    pipeline_codes: tuple[str, ...] = ()
    with_warehouse: bool = False
    preview_table: str | None = None
    rehash_target: str | None = None
    binding_tag: str | None = None
    reset_position: PositionKind | None = None
    attempt_id: int | None = None

    def __post_init__(self) -> None:
        """Require a pipeline for run controls, and keep the two selections distinct."""
        super().__post_init__()
        if self.definition:
            optional_text("pipeline_code", self.pipeline_code)
            optional_text("preview_table", self.preview_table)
            optional_text("rehash_target", self.rehash_target)
            optional_text("binding_tag", self.binding_tag)
            if self.run_key is not None or (self.run_id is not None and self.pipeline_code is None):
                raise UsageError("definition capabilities accept a run_id only with pipeline_code")
            if self.attempt_id is not None and self.attempt_id < 1:
                raise UsageError("attempt_id must be positive; select a recorded attempt")
            if self.reset_position is not None and self.run_id is None:
                raise UsageError("reset_position requires a selected run_id")
            if self.task_code is not None and self.pipeline_code is None:
                raise UsageError("task_code needs pipeline_code for definition capabilities")
            if self.pipeline_code is not None and self.pipeline_codes:
                raise UsageError("choose either pipeline_code or pipeline_codes")
        else:
            require_text("pipeline_code", self.pipeline_code)
            if (
                self.pipeline_codes
                or self.with_warehouse
                or self.preview_table is not None
                or self.rehash_target is not None
                or self.binding_tag is not None
                or self.reset_position is not None
                or self.attempt_id is not None
            ):
                raise UsageError(
                    "pipeline_codes, with_warehouse, preview_table, rehash_target, binding_tag, "
                    "attempt_id and "
                    "reset_position require "
                    "definition capabilities"
                )
        optional_text("task_code", self.task_code)


@dataclass(frozen=True, kw_only=True)
class RunId(Request):
    """One pipeline run, by id."""

    run_id: int | str

    def __post_init__(self) -> None:
        """Refuse an id that cannot exist."""
        if isinstance(self.run_id, str):
            require_text("run_id", self.run_id, limit=512)
        elif self.run_id < 1:
            raise UsageError(f"`run_id` is {self.run_id}; give a positive run id")


@dataclass(frozen=True, kw_only=True)
class AttemptId(Request):
    """One task attempt, by id."""

    attempt_id: int

    def __post_init__(self) -> None:
        """Refuse an id that cannot exist."""
        if self.attempt_id < 1:
            raise UsageError(f"`attempt_id` is {self.attempt_id}; give a positive attempt id")


@dataclass(frozen=True, kw_only=True)
class LogInput(AttemptId):
    """An attempt's log, from a byte offset."""

    offset: int = 0

    def __post_init__(self) -> None:
        """Require a byte offset representable by file and database drivers."""
        super().__post_init__()
        if not 0 <= self.offset <= 2**63 - 1:
            raise UsageError(
                f"`offset` is {self.offset}; expected 0..{2**63 - 1} bytes; "
                "give a nonnegative byte offset in that range"
            )


@dataclass(frozen=True, kw_only=True)
class MonitorInput(Request):
    """One page of the Operations Monitor across the projects the reader can see.

    ``window_hours`` bounds ended failures, recorded SLA breaches and missed starts; active
    runs are always included. ``cursor`` is the value a previous page returned.
    """

    bucket: MonitorBucket | None = None
    project_code: str | None = None
    window_hours: int = 24
    cursor: str | None = None

    def __post_init__(self) -> None:
        """Bound the window before reading anything."""
        optional_text("project_code", self.project_code)
        optional_text("cursor", self.cursor)
        if not 1 <= self.window_hours <= 168:
            raise UsageError(
                f"`window_hours` is {self.window_hours}; expected 1 to 168 (seven days); "
                "choose a shorter window"
            )


@dataclass(frozen=True, kw_only=True)
class LogEventsInput(AttemptId):
    """A page of an attempt's log events at a cursor: a line start's byte ``offset`` and ``line``.

    ``AFTER`` reads forward from the cursor, ``BEFORE`` reads the events that end at it,
    ``AROUND`` shows the event at the cursor with the events before it, and ``TAIL`` ignores
    the cursor and reads the end of the log. ``severity``, ``find`` and ``timed`` (step lines
    that end with their elapsed seconds) keep only matching events.
    """

    window: LogWindow = LogWindow.TAIL
    offset: int = 0
    line: int = 1
    severity: tuple[LogSeverity, ...] = ()
    find: str | None = None
    timed: bool = False

    def __post_init__(self) -> None:
        """Refuse a cursor that cannot be a line start, and an oversized search."""
        super().__post_init__()
        if not 0 <= self.offset <= 2**63 - 1 or not 1 <= self.line <= 2**63 - 1:
            raise UsageError(
                f"`offset` {self.offset} and `line` {self.line}: expected a byte offset of "
                "0 or more and a line of 1 or more; give the cursor a previous page returned"
            )
        optional_text("find", self.find)
        if self.find is not None and len(self.find) > 200:
            raise UsageError(f"`find` has {len(self.find)} characters; give at most 200")


@dataclass(frozen=True, kw_only=True)
class ControlId(Request):
    """One recorded control request, by id."""

    control_id: int

    def __post_init__(self) -> None:
        """Refuse an id that cannot exist."""
        if self.control_id < 1:
            raise UsageError(f"`control_id` is {self.control_id}; give a positive request id")


@dataclass(frozen=True, kw_only=True)
class HistoryInput(RunFilter):
    """Which history to read: a task's or the pipeline's, for one run or a page of runs.

    ``before`` is an exclusive run-id cursor; ``all`` lists runs instead of selecting one.
    """

    task_code: str | None = None
    all: bool = False
    limit: int = 20
    before: int | None = None
    cells: bool = False
    extra_run_id: int | None = None
    pool: str | None = None
    agent: int | None = None
    failure_class: FailureClass | None = None
    run_status: tuple[RunStatus, ...] = ()

    def __post_init__(self) -> None:
        """Bound the page before reading it."""
        super().__post_init__()
        optional_text("task_code", self.task_code)
        optional_text("pool", self.pool)
        if self.cells and (self.pipeline_code is None or self.task_code is not None):
            raise UsageError("`cells` needs `pipeline_code` and no `task_code`; select a pipeline")
        if self.extra_run_id is not None and (
            not self.cells or not self.all or self.extra_run_id < 1
        ):
            raise UsageError("`extra_run_id` needs a positive run id with `all` and `cells`")
        if (
            (self.pool, self.agent, self.failure_class) != (None, None, None) or self.run_status
        ) and (self.task_code is not None or not self.all):
            raise UsageError(
                "`pool`, `agent`, `failure_class` and `run_status` filter a list of pipeline "
                "runs; give `all` and omit `task_code`"
            )
        if self.task_code is not None and self.pipeline_code is None:
            raise UsageError("`task_code` needs `pipeline_code`; choose its pipeline")
        if not 1 <= self.limit <= 100:
            raise UsageError(f"`limit` is {self.limit}; give 1 to 100")
        if self.before is not None and self.before < 1:
            raise UsageError(f"`before` is {self.before}; give a positive run id")
        if self.all and (self.run_id is not None or self.run_key is not None):
            raise UsageError("`all` lists runs; omit `run_id` and `run_key`")


@dataclass(frozen=True, kw_only=True)
class AuditInput(TagFilter):
    """Recorded requests, optionally for one pipeline, since a moment, or only the caller's."""

    pipeline_code: str | None = None
    since: datetime | None = None
    mine: bool = False

    def __post_init__(self) -> None:
        """Refuse a blank code."""
        super().__post_init__()
        optional_text("pipeline_code", self.pipeline_code)


@dataclass(frozen=True, kw_only=True)
class ValidateInput(TagFilter):
    """Every active pipeline's metadata, or one pipeline's."""

    pipeline_code: str | None = None

    def __post_init__(self) -> None:
        """Refuse a blank code."""
        super().__post_init__()
        optional_text("pipeline_code", self.pipeline_code)


@dataclass(frozen=True, kw_only=True)
class LineageInput(Request):
    """Which stored or freshly traced lineage to read."""

    table: str | None = None
    column: str | None = None
    direction: LineageDirection = LineageDirection.BOTH
    depth: int | None = None
    as_of: str | None = None
    version: int | None = None

    def __post_init__(self) -> None:
        """Reject incompatible selectors before reading the Engine DB."""
        if self.column and not self.table:
            raise UsageError("`column` needs `table`")
        if self.depth is not None and self.depth < 1:
            raise UsageError(f"`depth` must be 1 or more, got {self.depth}")
        if self.as_of is not None and self.version is not None:
            raise UsageError("`as_of` and `version` are mutually exclusive; choose one")
        if self.version is not None and (self.table is None or self.version < 1):
            raise UsageError(
                f"`version` needs `table` and a positive version number; got table "
                f"{self.table!r}, version {self.version}; choose a table and version"
            )

    @property
    def upstream(self) -> bool:
        """Whether the trace follows sources."""
        return self.direction != LineageDirection.DOWNSTREAM

    @property
    def downstream(self) -> bool:
        """Whether the trace follows consumers."""
        return self.direction != LineageDirection.UPSTREAM


@dataclass(frozen=True, kw_only=True)
class LineageReparseInput(LineageInput):
    """Work every task's lineage out again, then trace it."""

    def __post_init__(self) -> None:
        """Refuse history: a re-parse traces the current lineage."""
        super().__post_init__()
        if self.as_of is not None or self.version is not None:
            raise UsageError("a lineage re-parse cannot read history; omit `as_of` and `version`")


@dataclass(frozen=True, kw_only=True)
class RunRequest(RunSelection):
    """One pipeline, task, lifecycle step or backfill request.

    ``reason`` is recorded with every request and required by STRICT project governance.
    """

    params: tuple[str, ...] = field(default=(), metadata={"audit": False})
    request_key: str | None = None
    task_code: str | None = None
    standalone: bool = False
    init_only: bool = False
    force: bool = False
    ignore_dependencies: bool = False
    rerun: bool = False
    dry_run: bool = field(default=False, metadata={"omit_default": True})
    with_downstream: bool = False
    skip: bool = False
    run_date: date | None = None
    backfill_from: date | None = None
    backfill_to: date | None = None
    reason: str | None = None
    full_refresh: bool = False
    empty_targets: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Refuse incompatible requests before any resources are opened."""
        super().__post_init__()
        optional_text("task_code", self.task_code)
        if self.reason is not None and len(self.reason) > MAX_REASON:
            raise UsageError(f"`reason` has {len(self.reason)} characters; give at most 4096")
        if self.standalone and (not self.task_code or self.force or self.rerun):
            raise UsageError("`standalone` requires `task_code`, without `force` or `rerun`")
        if self.task_code and self.init_only:
            raise UsageError("choose one of `task_code` or `init_only`")
        if self.force and self.init_only:
            raise UsageError("`force` runs tasks; it does not apply to `init_only`")
        if (self.ignore_dependencies or self.rerun) and not self.task_code:
            raise UsageError(
                "`ignore_dependencies` and `rerun` apply to one task: give `task_code`"
            )
        if self.ignore_dependencies and self.rerun:
            raise UsageError("`rerun` already runs the task without checking its dependencies")
        if self.force and (self.ignore_dependencies or self.rerun):
            option = "rerun" if self.rerun else "ignore_dependencies"
            raise UsageError(f"`{option}` and `force` are different overrides: choose one")
        if self.with_downstream and not (self.rerun or self.standalone or self.full_refresh):
            raise UsageError("`with_downstream` goes with `rerun`, `standalone` or `full_refresh`")
        if self.with_downstream and self.full_refresh and not self.task_code:
            raise UsageError("`with_downstream` needs the `task_code` a full refresh starts from")
        if self.skip and (self.task_code or self.init_only or self.force):
            raise UsageError("`skip` records a whole run SKIPPED; it takes only `reason`")
        if self.dry_run and (
            not self.rerun or self.params or self.full_refresh or self.skip or self.backfill
        ):
            raise UsageError("dry_run previews a task rerun; give rerun and task_code only")
        self._check_backfill()
        self._check_full_refresh()

    def _check_full_refresh(self) -> None:
        if not self.full_refresh:
            if self.empty_targets:
                raise UsageError("`empty_targets` confirms a full refresh; add `full_refresh`")
            return
        clash = [
            name
            for name, given in (
                ("backfill", self.backfill),
                ("skip", self.skip),
                ("rerun", self.rerun),
                ("force", self.force),
                ("params", self.params),
                ("run_id", self.run_id is not None),
                ("run_key", self.run_key is not None),
                ("standalone", self.standalone),
            )
            if given
        ]
        if clash:
            raise UsageError(
                f"`full_refresh` starts its own run and cannot go with `{clash[0]}`; "
                "run the full refresh by itself, then run the others as usual"
            )
        if self.reason is None or not self.reason.strip():
            raise UsageError("`full_refresh` rewrites history and needs a `reason`; give one")

    def _check_backfill(self) -> None:
        if (self.backfill_from is None) != (self.backfill_to is None):
            raise UsageError("a backfill needs both `backfill_from` and `backfill_to`")
        if self.backfill and (self.task_code or self.init_only or self.force or self.skip):
            raise UsageError("a backfill runs the whole pipeline once per date; it takes `reason`")
        if (self.run_id is not None or self.run_key is not None) and (self.backfill or self.skip):
            raise UsageError("a backfill and `skip` create new runs; omit `run_id` and `run_key`")
        if self.run_date and (self.skip or self.backfill):
            raise UsageError("`run_date` cannot be combined with `skip` or a backfill")

    @property
    def backfill(self) -> tuple[date, date] | None:
        """The inclusive date range of a backfill request."""
        if self.backfill_from is None or self.backfill_to is None:
            return None
        return self.backfill_from, self.backfill_to


@dataclass(frozen=True, kw_only=True)
class MarkRequest(RunSelection):
    """A run, task or new stand-in run's status, or a task's watermark or offset reset."""

    reason: str = ""
    task_code: str | None = None
    status: RunStatus | None = None
    watermark: str | None = None
    offset: str | None = None
    rows: int | None = None
    stale: bool = False
    new_run: bool = False

    def __post_init__(self) -> None:
        """Refuse a mark that names two outcomes or none."""
        super().__post_init__()
        object.__setattr__(self, "reason", reason_text(self.reason))
        optional_text("task_code", self.task_code)
        if sum(value is not None for value in (self.status, self.watermark, self.offset)) != 1:
            raise UsageError("mark needs exactly one of `status`, `watermark` or `offset`")
        if self.status is not None and self.status not in MARKABLE_STATUSES:
            raise UsageError(
                f"`status` is {self.status!r}; choose one of {', '.join(MARKABLE_STATUSES)}"
            )
        if self.rows is not None and self.rows < 0:
            raise UsageError(f"`rows` is {self.rows}; give zero or more")
        for name in ("watermark", "offset"):
            if getattr(self, name) is not None and (
                not self.task_code or self.rows is not None or self.stale or self.new_run
            ):
                raise UsageError(
                    f"`{name}` needs `task_code`, without `status`, `rows`, `stale` or `new_run`"
                )
        if self.stale and (not self.task_code or self.new_run):
            raise UsageError("`stale` marks one task: give `task_code`, without `new_run`")
        if self.new_run and (self.run_id is not None or self.run_key is not None):
            raise UsageError("`new_run` creates a stand-in run; omit `run_id` and `run_key`")


@dataclass(frozen=True, kw_only=True)
class ReconcileInput(Request):
    """Fence expired owners, optionally within one pipeline or task."""

    pipeline_code: str | None = None
    task_code: str | None = None
    attest_ended: bool = False
    reason: str | None = None

    def __post_init__(self) -> None:
        """Refuse a task without the pipeline it belongs to."""
        if self.attest_ended:
            require_text("reason", self.reason)
        optional_text("reason", self.reason)
        optional_text("pipeline_code", self.pipeline_code)
        optional_text("task_code", self.task_code)
        if self.task_code and self.pipeline_code is None:
            raise UsageError("`task_code` needs `pipeline_code`")


@dataclass(frozen=True, kw_only=True)
class ControlRequest(RunSelection):
    """One exact run or task scope, or a definition pause; repeated keys keep their identity."""

    action: ControlAction
    dry_run: bool = field(default=False, metadata={"omit_default": True})
    reason: str = ""
    task_code: str | None = None
    request_key: str | None = None

    outcome: RunStatus | None = None
    active_runs: ActiveRuns | None = None
    expires_at: datetime | None = None
    replace: bool = False
    then: ResumeChoice | None = None

    def __post_init__(self) -> None:
        """Validate the action boundary before changing any admission or attempt state."""
        super().__post_init__()
        object.__setattr__(self, "reason", reason_text(self.reason))
        optional_text("task_code", self.task_code)
        if self.dry_run and self.action not in {ControlAction.RECOVER, ControlAction.RESTART}:
            raise UsageError(f"dry_run with {self.action}: choose RECOVER or RESTART")
        if self.then is not None and self.then not in tuple(ResumeChoice):
            raise UsageError(
                f"`then`={self.then!r}; expected run-now, catch-up or wait; choose one"
            )
        if self.outcome is not None and self.outcome not in MARKABLE_STATUSES:
            raise UsageError(f"`outcome`={self.outcome!r}; expected SUCCESS, FAILED or SKIPPED")
        if self.expires_at is not None and self.expires_at.utcoffset() is None:
            raise UsageError(
                f"`expires_at`={self.expires_at.isoformat()!r}; expected ISO-8601 with a timezone "
                "offset, for example 2026-12-01T12:00:00+00:00; supply an offset"
            )
        if self.action != ControlAction.PAUSE and (
            self.outcome is not None or self.expires_at is not None or self.replace
        ):
            raise UsageError("outcome, expires_at and replace apply only to pause; omit them")
        identity = f"pipeline {self.pipeline_code}" + (
            f" task {self.task_code}" if self.task_code else ""
        )
        if self.active_runs is not None and self.active_runs not in tuple(ActiveRuns):
            raise UsageError(
                f"{identity}: active_runs={self.active_runs!r}; "
                "expected DRAIN or FINISH; choose one"
            )
        if self.task_code is not None and self.active_runs is not None:
            raise UsageError(
                f"{identity}: active_runs={self.active_runs}; "
                "task pauses take an outcome, not --active-runs; omit --active-runs "
                "and supply --outcome SUCCESS, SKIPPED or FAILED"
            )
        if self.action != ControlAction.PAUSE and self.active_runs is not None:
            raise UsageError(
                f"{identity}: active_runs={self.active_runs}; expected this only for "
                "pipeline pause; omit --active-runs"
            )
        if (
            self.action == ControlAction.PAUSE
            and self.task_code is not None
            and self.outcome is None
        ):
            raise UsageError(
                f"{identity}: outcome=None; "
                "a task pause needs --outcome SUCCESS, SKIPPED or FAILED; "
                "supply --outcome"
            )
        if self.task_code is None and (self.outcome is not None or self.expires_at is not None):
            raise UsageError("outcome and expires_at need task_code; name the task")
        if self.request_key is not None:
            require_text("request_key", self.request_key, limit=128)


@dataclass(frozen=True, kw_only=True)
class BulkControlRequest(Request):
    """A bounded explicit selection whose objects succeed or fail independently."""

    MAX_REQUESTS: ClassVar[int] = 100
    requests: tuple[ControlRequest, ...]

    def __post_init__(self) -> None:
        """Every object names its run and key, so no object falls back to an active run."""
        if any(request.dry_run for request in self.requests):
            raise UsageError("dry_run previews one request; submit it outside a bulk control")
        if not 1 <= len(self.requests) <= self.MAX_REQUESTS:
            raise UsageError(
                f"`requests` has {len(self.requests)} objects; "
                f"give 1 to {self.MAX_REQUESTS} explicit objects"
            )
        for request in self.requests:
            if request.action in DEFINITION_CONTROLS:
                if request.run_id is not None or request.run_key is not None:
                    raise UsageError(
                        "definition controls name a pipeline or task; omit run identities"
                    )
                continue
            if request.request_key is None or (request.run_id is None and request.run_key is None):
                raise UsageError(
                    "every object in `requests` needs `run_id` or `run_key` and `request_key`; "
                    "implicit active-run selection is unsafe across a batch"
                )
        if len({r.request_key for r in self.requests if r.request_key is not None}) != sum(
            r.request_key is not None for r in self.requests
        ):
            raise UsageError("`request_key` values repeat; give each selected object a unique key")
