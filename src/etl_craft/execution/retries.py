"""Persist automatic retry admission; delayed attempts use no agent slots."""

from __future__ import annotations

from collections.abc import Mapping, Set
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import Boolean
from sqlalchemy.engine import Engine

from etl_craft.config import ConnectorConfig
from etl_craft.core.actor import SYSTEM_ACTOR, acting_as, current_actor
from etl_craft.core.enums import AttemptStatus, Handler, RetryOn, RunStatus
from etl_craft.core.errors import StaleTransitionError
from etl_craft.core.script_kinds import script_kind
from etl_craft.core.task_parameter_specs import (
    RETRIES_SPEC,
    RETRY_BACKOFF_SPEC,
    RETRY_DELAY_SECONDS_SPEC,
    RETRY_ON_SPEC,
)
from etl_craft.core.task_parameters import (
    read_enum_with_source,
    read_float,
    read_int,
    resolve_default,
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
    params: Mapping[str, str], config: ConnectorConfig, handler: Handler, *, task: str
) -> RetryPolicy:
    """Read and validate common task retry parameters, with orchestration defaults."""
    retries = read_int(
        params,
        RETRIES_SPEC,
        task=task,
        handler=handler,
        config_value=config.retries or 0,
    )
    delay_seconds = read_int(params, RETRY_DELAY_SECONDS_SPEC, task=task, handler=handler)
    backoff = read_float(params, RETRY_BACKOFF_SPEC, task=task, handler=handler)
    kind = script_kind(params, task) if handler == Handler.PYTHON else None
    default = resolve_default(
        RETRY_ON_SPEC, handler, script_kind=kind, config_value=config.retry_on
    )
    retry_on, source = read_enum_with_source(
        params, RETRY_ON_SPEC, RetryOn, task=task, handler=handler, default=default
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
                detail = fetch_task_execution_detail(conn, row.task_id)
                policy = task_retry_policy(
                    params, config, Handler(detail.handler), task=detail.task_code
                )
                # A recovery reopened the run after this failure: the operator asked for the task
                # to run again, so the retry budget and the failure's class no longer apply.
                if row.status is None or not policy.retries or row.recovered:
                    if not pipeline_fail_options(params, task=detail.task_code)[0]:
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
