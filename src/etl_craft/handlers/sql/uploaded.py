"""What every uploaded merge needs, whichever way the warehouse keeps row protection."""

from __future__ import annotations

from datetime import datetime

from etl_craft.core.actor import Actor
from etl_craft.core.errors import SqlGuardError
from etl_craft.core.protection_state import ProtectionRequest
from etl_craft.core.uploads import UploadInfo
from etl_craft.handlers.sql.context import ActionContext


def admitted_uploads(action: ActionContext) -> tuple[UploadInfo, ...]:
    """Return the run's uploads with their accounts, refusing any other than it admitted."""
    context = action.context
    inputs = context.upload_inputs
    if tuple(u.upload_id for u in inputs) != tuple(u.upload_id for u in action.uploads):
        raise SqlGuardError(
            f"{context.pipeline_code}.{context.task_code}: upload account metadata differs; "
            "expected the run's recorded upload ids and accounts; reload the admitted task"
        )
    return inputs


def upload_request(upload: UploadInfo, now: datetime) -> ProtectionRequest:
    """Attribute one file's writes to the account that uploaded it."""
    return ProtectionRequest(
        Actor(upload.account, upload.actor_kind),
        f"upload {upload.upload_id}",
        "",
        now,
        upload.upload_id,
    )
