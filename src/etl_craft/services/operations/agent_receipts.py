"""Bind a receipt to the authenticated sender and a canonical request digest."""

from etl_craft.core.errors import UsageError
from etl_craft.engine.agent_receipts import ReceiptKey
from etl_craft.services.operations.agent_models import AgentRequest
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.serialization import request_digest


def receipt_key(ctx: OperationContext, action: str, request: AgentRequest) -> ReceiptKey | None:
    """Recognize old unkeyed clients and validate the identity a keyed client supplies."""
    if request.request_key is None:
        return None
    key = request.request_key
    if not key or len(key) > 128 or not key.isascii() or not key.isprintable():
        raise UsageError(
            f"{action}: invalid agent request key; expected 1 to 128 printable ASCII characters; "
            "supply a fresh request key"
        )
    if ctx.credential_token_id is None:
        raise UsageError(f"{action}: a receipt needs an authenticated agent credential")
    digest = request_digest(request)
    return ReceiptKey(ctx.credential_token_id, key, action, digest)
