"""Transactional replay evidence for an authenticated agent request."""

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.engine import Connection

from etl_craft.core.actor import current_actor
from etl_craft.core.errors import AgentReceiptConflictError
from etl_craft.engine.locks import advisory_key
from etl_craft.engine.queries import statement

RETRY_GRACE = timedelta(minutes=2)


@dataclass(frozen=True)
class ReceiptKey:
    """An agent's request identity and the digest of its original input."""

    credential_token_id: int
    request_key: str
    action: str
    request_sha256: str

    def parameters(self) -> dict[str, object]:
        """Supply the same scope to receipt reads and writes."""
        return {
            "credential_token_id": self.credential_token_id,
            "request_key": self.request_key,
        }


@dataclass(frozen=True)
class Receipt:
    """Replayable identifiers and statuses, without bearer credentials or row data."""

    attempt_id: int | None
    credential_sha256: str | None
    result: dict[str, object]


def read(conn: Connection, key: ReceiptKey, *, completed: bool = True) -> Receipt | None:
    """Serialize a request key and resolve its committed answer in the caller's transaction."""
    lock_key = advisory_key(f"agent-request:{key.credential_token_id}:{key.request_key}")
    conn.execute(statement(conn, "agent_request_receipt_lock"), {"lock_key": lock_key})
    rows = conn.execute(statement(conn, "agent_request_receipt"), key.parameters()).all()
    for row in rows:
        if row.action != key.action or row.request_sha256 != key.request_sha256:
            raise AgentReceiptConflictError(
                f"agent request key {key.request_key!r}, action {key.action}: "
                f"received digest {key.request_sha256}, stored digest {row.request_sha256} "
                f"for {row.action}; retry with the original input or use a fresh request key"
            )
        if row.completed == completed:
            return Receipt(row.attempt_id, row.credential_sha256, json.loads(row.result))
    return None


def record(conn: Connection, key: ReceiptKey, receipt: Receipt, *, completed: bool = True) -> None:
    """Append replay evidence in the same transaction as the agent mutation."""
    actor = current_actor()
    now = datetime.now(UTC)
    conn.execute(
        statement(conn, "agent_request_receipt_insert"),
        key.parameters()
        | {
            "completed": completed,
            "action": key.action,
            "request_sha256": key.request_sha256,
            "attempt_id": receipt.attempt_id,
            "credential_sha256": receipt.credential_sha256,
            "result": json.dumps(receipt.result),
            "actor": actor.name,
            "actor_kind": actor.kind,
            "now": now,
            "retry_until": now + RETRY_GRACE,
        },
    )
