"""Record one action's request in the audit, under the actor it acts as."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.engine import Row

from etl_craft.core.actor import acting_as
from etl_craft.core.enums import ActionName, ActionOutcome
from etl_craft.core.errors import EtlCraftError, MetadataError, RunRefusedError
from etl_craft.core.text import mask_arguments
from etl_craft.engine.audit import ActionRequest, command_request, register_engine
from etl_craft.services.operations.context import OperationContext

logger = logging.getLogger(__name__)


@contextmanager
def recorded(
    ctx: OperationContext,
    name: ActionName,
    arguments: Mapping[str, Any],
    *,
    on_completion: bool = False,
) -> Iterator[ActionRequest]:
    """Record once under the actor, immediately or in the action outcome transaction."""
    with (
        acting_as(ctx.actor),
        command_request(
            name, _http_arguments(ctx, arguments), project_id=ctx.project_id
        ) as request,
    ):
        if on_completion:
            request.engine = ctx.engine
        else:
            register_engine(ctx.engine)
        try:
            yield request
        except RunRefusedError as error:
            if name == ActionName.RUN:
                record_refusal(ctx, name, arguments, error)
            raise


def record_refusal(
    ctx: OperationContext, name: ActionName, arguments: Mapping[str, Any], error: EtlCraftError
) -> None:
    """Record one ``REFUSED`` row for a request that was turned away."""
    if name == ActionName.RUN:
        arguments = {**arguments, "refusal_reason": str(error)}
    with acting_as(ctx.actor):
        request = ActionRequest(
            name,
            mask_arguments(_http_arguments(ctx, arguments)),
            datetime.now(UTC),
            actor=ctx.actor,
            engine=ctx.engine,
            outcome=ActionOutcome.REFUSED,
            exit_code=error.exit_code,
            project_id=ctx.project_id,
        )
        request.record()
        if name == ActionName.UPLOAD:
            from etl_craft.core.uploads import UploadStatus
            from etl_craft.engine.queries import statement

            with ctx.engine.begin() as conn:
                conn.execute(
                    statement(conn, "upload_insert"),
                    {
                        "upload_id": request.action_id,
                        "pipeline_id": None,
                        "account": ctx.actor.name,
                        "file_name": "(no file)",
                        "size_bytes": 0,
                        "sha256": None,
                        "stored_name": None,
                        "status": UploadStatus.REFUSED,
                        "reason": str(mask_arguments({"reason": str(error)})["reason"]),
                        "now": request.requested_at,
                        "ended_at": datetime.now(UTC),
                    },
                )


def report_wrong_setting(
    ctx: OperationContext,
    row: Row[tuple[object, ...]],
    message: str,
    reported: dict[int, str],
) -> None:
    """Log and record a setting that keeps a pipeline's automatic work from starting.

    ``row`` names the project, the pipeline and, for an alert, its task. ``reported`` holds the
    last message about each of them by ID, so it is said once; the caller removes it when the
    setting is right again.
    """
    item = int(row._mapping.get("task_id", row.pipeline_id))
    if reported.get(item) == message:
        return
    logger.error("%s", message)
    work = {key: row._mapping[key] for key in ("pipeline_code", "task_code") if key in row._mapping}
    scope = replace(ctx, project_id=int(row.project_id))
    record_refusal(scope, ActionName.RUN, work, MetadataError(message))
    reported[item] = message


def _http_arguments(ctx: OperationContext, arguments: Mapping[str, Any]) -> Mapping[str, Any]:
    if ctx.client_address is None:
        return arguments
    return {
        **arguments,
        "_http": {"client_address": ctx.client_address, "scheme": ctx.client_scheme},
    }
