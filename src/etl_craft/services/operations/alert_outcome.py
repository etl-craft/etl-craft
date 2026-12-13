"""Explain alert task outcomes using their recorded deliveries and task status."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import bindparam
from sqlalchemy.engine import Connection, Row

from etl_craft.core.alerts import AlertOutcome, AlertStatus
from etl_craft.core.enums import RunStatus
from etl_craft.core.time import as_utc
from etl_craft.engine.queries import statement
from etl_craft.services.operations.models import RunView, TaskRunView

ENDED = frozenset({RunStatus.SUCCESS, RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.SKIPPED})


@dataclass(frozen=True)
class AlertDeliveryFact:
    """One recorded delivery step, without channel credentials or receiver text."""

    channel: str
    trigger: str
    status: str
    created_at: datetime
    alert_run_id: int


@dataclass(frozen=True)
class AlertState:
    """An alert task's outcome for one run, and why."""

    condition: bool
    outcome: AlertOutcome
    reason: str
    deliveries: tuple[AlertDeliveryFact, ...] = ()


def source_deliveries(conn: Connection, run_ids: Sequence[int]) -> list[Row[Any]]:
    """Return every delivery recorded for these source runs, oldest first."""
    if not run_ids:
        return []
    query = statement(conn, "alert_source_deliveries").bindparams(
        bindparam("run_ids", expanding=True)
    )
    return list(conn.execute(query, {"run_ids": sorted(run_ids)}))


def _task_rows(rows: Sequence[Row[Any]], run_id: int, task_id: int) -> list[Row[Any]]:
    prefix = f"task:{task_id}:"
    return [r for r in rows if r.source_run_id == run_id and r.event_id.startswith(prefix)]


def _delivered(rows: Sequence[Row[Any]]) -> AlertOutcome | None:
    """Sent once any event was accepted; failed when one failed for good; else still sending."""
    statuses = {r.status for r in rows}
    if not statuses:
        return None
    if AlertStatus.SENT in statuses:
        return AlertOutcome.SENT
    return AlertOutcome.FAILED if AlertStatus.FAILED in statuses else AlertOutcome.SENDING


@dataclass(frozen=True)
class AlertTask:
    """The alert task and run an outcome is asked for."""

    run: RunView
    task_id: int
    task: TaskRunView | None
    params: Mapping[str, str]

    @property
    def run_id(self) -> int:
        """Return the run the outcome is for."""
        return self.run.pipeline_run_id

    @property
    def task_status(self) -> RunStatus | None:
        """Return the alert's own task status in the run, if it has a task row."""
        return None if self.task is None else self.task.status


def alert_state(conn: Connection, alert: AlertTask, condition: str) -> AlertState:
    """Say what the alert did for the run: from its deliveries, its condition or the run."""
    mine = _task_rows(source_deliveries(conn, [alert.run_id]), alert.run_id, alert.task_id)
    facts = tuple(
        AlertDeliveryFact(r.channel, r.trigger, r.status, as_utc(r.created_at), r.alert_run_id)
        for r in mine
    )
    delivered = _delivered(mine)
    decision = conn.execute(
        statement(conn, "alert_condition"), {"run_id": alert.run_id, "task_id": alert.task_id}
    ).scalar_one_or_none()
    # Delivery treats an alert with a recorded condition decision as a condition alert too.
    if condition or decision is not None:
        reason = decision or f"condition [{condition}]"
        return _condition_state(alert, reason, delivered, facts)
    events = alert.params.get("ALERT_ON") or "the channel's default events"
    if delivered is not None:
        return AlertState(False, delivered, f"ALERT_ON: {events}", facts)
    if alert.run.status in ENDED:
        return AlertState(
            False,
            AlertOutcome.SKIPPED,
            f"Nothing was sent: no event in ALERT_ON ({events}) happened in this run.",
        )
    return AlertState(
        False,
        AlertOutcome.WAITING,
        f"Sends after the run ends if its outcome is in ALERT_ON ({events}); LOST, "
        "SLA_BREACH and gate-wait events send when they happen.",
    )


def _condition_state(
    alert: AlertTask,
    reason: str,
    delivered: AlertOutcome | None,
    facts: tuple[AlertDeliveryFact, ...],
) -> AlertState:
    if delivered is not None:
        return AlertState(True, delivered, reason, facts)
    if alert.task_status in {RunStatus.SKIPPED, RunStatus.SUCCESS}:
        return AlertState(True, AlertOutcome.SKIPPED, f"Nothing was sent: {reason}.", facts)
    if alert.task_status == RunStatus.FAILED:
        return AlertState(True, AlertOutcome.FAILED, "The alert task failed before sending.", facts)
    return AlertState(True, AlertOutcome.WAITING, f"Sends when {reason} is true.", facts)
