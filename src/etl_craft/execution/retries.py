"""Persist automatic retry admission; delayed attempts use no agent slots."""

from __future__ import annotations

from collections.abc import Mapping, Set
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import Boolean
from sqlalchemy.engine import Engine

from etl_craft.config import ConnectorConfig
from etl_craft.core.actor import SYSTEM_ACTOR, acting_as, current_actor
from etl_craft.core.enums import AttemptStatus, Handler, RetryOn, RunStatus, ScriptKind
from etl_craft.core.errors import MetadataError, StaleTransitionError
from etl_craft.core.script_kinds import script_kind
from etl_craft.core.task_parameters import (
    COMMON_SPECS,
    ReadContext,
    read_enum,
    read_float,
    read_int,
)
from etl_craft.core.time import as_utc
from etl_craft.engine import standing_pauses, transitions
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.tasks import fetch_task_execution_detail, fetch_task_parameters
from etl_craft.engine.run_definitions import for_run
from etl_craft.handlers.parameters import pipeline_fail_options


@dataclass(frozen=True)
class RetryPolicy:
    """Additional attempts and capped exponential delay after each failure."""

    retries: int
    delay_seconds: int
    backoff: float
    retry_on: RetryOn = RetryOn.TRANSIENT
    source: str = "Orchestration.Retry_on default"

    def delay(self, attempt_number: int) -> float:
        """Return the delay after this attempt, capped at one hour."""
        if not self.delay_seconds:
            return 0
        try:
            return min(3600.0, self.delay_seconds * self.backoff ** (attempt_number - 1))
        except OverflowError:
            return 3600.0


def task_retry_policy(
    params: Mapping[str, str], config: ConnectorConfig, handler: str, *, task: str = ""
) -> RetryPolicy:
    """Read and validate common task retry parameters, with orchestration defaults."""
    resolved_handler = Handler(handler) if handler in Handler._value2member_map_ else None
    retries = read_int(
        params,
        "RETRIES",
        task=task,
        handler=resolved_handler,
        default=config.retries or 0,
        error_type=MetadataError,
    )
    delay_seconds = read_int(
        params,
        "RETRY_DELAY_SECONDS",
        task=task,
        handler=resolved_handler,
        error_type=MetadataError,
    )
    backoff = read_float(
        params,
        "RETRY_BACKOFF",
        task=task,
        handler=resolved_handler,
        error_type=MetadataError,
    )
    utility_python = (
        resolved_handler == Handler.PYTHON
        and script_kind(params, task or "Python task") == ScriptKind.UTILITY
    )
    spec_override = (
        resolved_handler is not None
        and resolved_handler in COMMON_SPECS["RETRY_ON"].handler_defaults
    )
    if utility_python:
        effective_default: RetryOn = RetryOn.NONE
        default_source = f"{handler} default"
    elif spec_override:
        raw_default = COMMON_SPECS["RETRY_ON"].default_for(resolved_handler)
        assert isinstance(raw_default, RetryOn)
        effective_default = raw_default
        default_source = f"{handler} default"
    else:
        effective_default = config.retry_on
        default_source = "Orchestration.Retry_on default"
    source = "CFG_TASK_PARAMETERS.RETRY_ON parameter" if "RETRY_ON" in params else default_source
    retry_on = read_enum(
        params,
        "RETRY_ON",
        RetryOn,
        default=effective_default,
        context=ReadContext(task=task, handler=resolved_handler, error_type=MetadataError),
    )
    return RetryPolicy(retries, delay_seconds, backoff, retry_on, source)


@acting_as(SYSTEM_ACTOR)
def refresh_retries(
    engine: Engine, config: ConnectorConfig, pipeline_run_id: int, task_ids: Set[int]
) -> tuple[dict[int, datetime], set[int]]:
    """Queue eligible failures once; return delayed attempts and exhausted task IDs."""
    with for_run(engine, pipeline_run_id):
        waiting: dict[int, datetime] = {}
        exhausted: set[int] = set()
        with engine.begin() as conn:
            rows = conn.execute(
                statement(conn, "retry_attempts").columns(retryable=Boolean, recovered=Boolean),
                {"pipeline_run_id": pipeline_run_id},
            ).all()
            for row in rows:
                if row.task_id not in task_ids:
                    continue
                if row.status == AttemptStatus.QUEUED and row.not_before is not None:
                    waiting[row.task_id] = as_utc(row.not_before)
                    continue
                if row.status == AttemptStatus.HANDED_OFF and (
                    row.marked or row.task_status != RunStatus.FAILED or row.retry_on != RetryOn.ANY
                ):
                    exhausted.add(row.task_id)
                    continue
                if row.task_status != RunStatus.FAILED or row.status not in {
                    None,
                    AttemptStatus.FAILED,
                    AttemptStatus.TIMED_OUT,
                    AttemptStatus.LOST,
                    AttemptStatus.HANDED_OFF,
                }:
                    continue
                params = fetch_task_parameters(conn, row.task_id)
                policy = task_retry_policy(
                    params,
                    config,
                    fetch_task_execution_detail(conn, row.task_id).handler,
                )
                # A recovery reopened the run after this failure: the operator asked for the task
                # to run again, so the retry budget and the failure's class no longer apply.
                if row.status is None or not policy.retries or row.recovered:
                    if not pipeline_fail_options(params)[0]:
                        exhausted.add(row.task_id)
                    continue
                # Retries bound automatic attempts since the run last started or was recovered.
                if not row.retryable or row.tries > policy.retries:
                    exhausted.add(row.task_id)
                    continue
                due = datetime.now(UTC) + timedelta(seconds=policy.delay(row.tries))
                context = conn.execute(
                    statement(conn, "control_run_context"), {"run_id": pipeline_run_id}
                ).one()
                standing_pauses.lock(conn, context.pipeline_id)
                if standing_pauses.drains(conn, context.pipeline_id, pipeline_run_id):
                    waiting[row.task_id] = due
                    continue
                try:
                    queued = transitions.queue_attempt(
                        conn,
                        row.task_run_id,
                        current_actor(),
                        not_before=due,
                        previous_attempt_id=row.attempt_id,
                    )
                    transitions.set_attempt_retry_policy(conn, queued, policy.retry_on)
                except StaleTransitionError:
                    continue
                waiting[row.task_id] = due
        return waiting, exhausted
