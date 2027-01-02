"""Immutable command requests and metadata changes made through the Engine DB."""

from __future__ import annotations

import json
import logging
import socket
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.core.actor import Actor, current_actor
from etl_craft.core.enums import ActionOutcome
from etl_craft.core.errors import EtlCraftError, ExitCode, HandlerError
from etl_craft.core.text import mask_arguments
from etl_craft.dialects.engine import for_engine
from etl_craft.engine.queries import statement

logger = logging.getLogger(__name__)


@dataclass
class ActionRequest:
    """One command request, recorded once when its Engine DB becomes available."""

    command: str
    arguments: dict[str, Any]
    requested_at: datetime
    actor: Actor = field(default_factory=current_actor)
    engine: Engine | None = None
    recorded: bool = False
    action_id: int | None = None
    outcome: ActionOutcome = ActionOutcome.REQUESTED
    exit_code: int | None = None
    project_id: int | None = None

    def record(self) -> None:
        """Record the request itself; flow outcomes belong to run and attempt logs."""
        if self.recorded or self.engine is None:
            return
        engine = self.engine
        if not for_engine(engine).existing_tables(engine, ("aud_actions",)):
            return
        with engine.begin() as conn:
            self.write(conn)

    def write(self, conn: Connection) -> None:
        """Record in the caller's outcome transaction when the action must commit atomically."""
        if self.recorded:
            return
        pipeline = None
        if self.arguments.get("pipeline_code") and self.project_id is not None:
            pipeline = conn.execute(
                statement(conn, "action_pipeline"),
                {"code": self.arguments["pipeline_code"], "audit_project_id": self.project_id},
            ).scalar_one_or_none()
        task = None
        if pipeline is not None and self.arguments.get("task_code"):
            task = conn.execute(
                statement(conn, "action_task"),
                {"pipeline": pipeline, "code": self.arguments["task_code"]},
            ).scalar_one_or_none()
        original = _request.get()
        linked = (
            original is not None
            and original is not self
            and original.action_id is not None
            and original.command == self.command
            and self.outcome != ActionOutcome.REQUESTED
        )
        if linked:
            assert original is not None
            self.arguments = {**self.arguments, "_request_action_id": original.action_id}
        actor = self.actor
        payload = json.dumps(self.arguments, default=str)
        result = conn.execute(
            statement(conn, "action_insert"),
            {
                "started": self.requested_at,
                "ended": datetime.now(UTC),
                "actor": actor.name,
                "kind": actor.kind.value,
                "host": socket.gethostname(),
                "command": self.command,
                "arguments": payload,
                "pipeline": pipeline,
                "project": self.project_id,
                "task": task,
                "outcome": self.outcome,
                "exit_code": self.exit_code,
            },
        )
        self.action_id = int(result.scalar_one())
        self.recorded = True
        if linked:
            assert original is not None
            original.outcome, original.exit_code = self.outcome, self.exit_code


_request: ContextVar[ActionRequest | None] = ContextVar("etl_craft_action_request", default=None)


def register_engine(engine: Engine) -> None:
    """Bind a command's first Engine DB and record its request, including rejected operations."""
    request = _request.get()
    if request is None:
        return
    request.engine = engine
    request.record()


@contextmanager
def command_request(
    command: str, arguments: Mapping[str, Any], *, project_id: int | None = None
) -> Iterator[ActionRequest]:
    """Append a request and its command completion once the Engine DB is bound."""
    payload = {key: value for key, value in arguments.items() if key != "handler"}
    request = ActionRequest(
        command, mask_arguments(payload), datetime.now(UTC), project_id=project_id
    )
    token = _request.set(request)
    outcome, exit_code = ActionOutcome.SUCCESS, ExitCode.SUCCESS
    try:
        yield request
    except BaseException as error:
        outcome = ActionOutcome.FAILURE
        exit_code = error.exit_code if isinstance(error, EtlCraftError) else ExitCode.UNEXPECTED
        raise
    finally:
        try:
            request.record()
            if request.action_id is not None and request.outcome == ActionOutcome.REQUESTED:
                completion = ActionRequest(
                    command,
                    {**request.arguments, "_request_action_id": request.action_id},
                    datetime.now(UTC),
                    actor=request.actor,
                    engine=request.engine,
                    outcome=outcome,
                    exit_code=exit_code,
                    project_id=request.project_id,
                )
                completion.record()
        except SQLAlchemyError:
            logger.exception("could not record %s request in the Engine DB", command)
        finally:
            _request.reset(token)


def current_request() -> ActionRequest | None:
    """Return the audited request being served, for an action that records its completion."""
    return _request.get()


def request_writer_id(subject: str) -> int:
    """Return the EC_ROW_ID writer of work outside a task run: its audited request, negated.

    Task runs number rows from their positive ``EC_TASK_RUN_ID``; the sign keeps the two apart.
    """
    request = current_request()
    if request is None or request.action_id is None:
        raise HandlerError(
            f"{subject}: no audited request to number ROW_IDs from; expected a recorded "
            "etl-craft action; run it through the etl-craft CLI or API"
        )
    return -request.action_id
