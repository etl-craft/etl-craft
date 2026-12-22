"""Append-only audit ledger of warehouse scratch tables that failed cleanup."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.engine import Connection

from etl_craft.core.actor import Actor, current_actor
from etl_craft.core.enums import ScratchEventKind
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.pipelines import current_project_id


@dataclass(frozen=True)
class ScratchEvent:
    """One append-only scratch-leftover audit event."""

    project_id: int
    target_object: str
    scratch_object: str
    event_kind: ScratchEventKind
    attempt_id: int | None
    task_run_id: int | None
    error_message: str | None
    actor: Actor


def target_key(target_object: str) -> str:
    """Normalize a qualified target name for per-target leftover lookup."""
    return target_object.strip().lower()


def record_event(conn: Connection, event: ScratchEvent) -> None:
    """Append a LEFT_BEHIND or DROPPED event for one warehouse scratch object."""
    conn.execute(
        statement(conn, "scratch_leftover_insert"),
        {
            "project_id": event.project_id,
            "target_key": target_key(event.target_object),
            "target_object": event.target_object,
            "scratch_object": event.scratch_object,
            "event_kind": str(event.event_kind),
            "attempt_id": event.attempt_id,
            "task_run_id": event.task_run_id,
            "error_message": event.error_message,
            "actor": event.actor.name,
            "actor_kind": event.actor.kind.value,
            "now": datetime.now(UTC),
        },
    )


def pending(conn: Connection, *, project_id: int, target_object: str) -> tuple[str, ...]:
    """Return scratch objects left behind on ``target_object`` with no later DROPPED event."""
    rows = conn.execute(
        statement(conn, "scratch_leftovers_pending"),
        {"project_id": project_id, "target_key": target_key(target_object)},
    ).all()
    return tuple(str(row.scratch_object) for row in rows)


def load_for_store(store: object, target_object: str) -> tuple[str, ...]:
    """Read pending leftovers for ``target_object`` using a ``LocalTaskStore``."""
    from etl_craft.engine.task_store import LocalTaskStore

    assert isinstance(store, LocalTaskStore)
    with store.engine.connect() as conn:
        return pending(conn, project_id=current_project_id(), target_object=target_object)


def record_for_store(
    store: object,
    target_object: str,
    scratch_object: str,
    *,
    dropped: bool = False,
    error_message: str | None = None,
) -> None:
    """Record a LEFT_BEHIND or DROPPED event using a ``LocalTaskStore``."""
    from etl_craft.engine.task_store import LocalTaskStore

    assert isinstance(store, LocalTaskStore)
    event = ScratchEvent(
        project_id=current_project_id(),
        target_object=target_object,
        scratch_object=scratch_object,
        event_kind=ScratchEventKind.DROPPED if dropped else ScratchEventKind.LEFT_BEHIND,
        attempt_id=store.identity.attempt_id,
        task_run_id=store.identity.task_run_id,
        error_message=error_message,
        actor=current_actor(),
    )
    if store.transaction is not None:
        record_event(store.transaction, event)
        return
    with store.engine.begin() as conn:
        record_event(conn, event)
