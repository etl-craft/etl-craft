"""What a protected write keeps in Python, whichever way the warehouse's values are hashed."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from etl_craft.core.errors import SqlGuardError
from etl_craft.core.protection import ProtectionEvent
from etl_craft.core.protection_state import ProtectionRequest, RowProtection
from etl_craft.handlers.sql.protection_columns import business_columns, contract
from etl_craft.handlers.sql.session import Session
from etl_craft.handlers.sql.spec import SqlTask


class ProtectionGuard:
    """One target mutation's locks, writers and write-ahead events."""

    def __init__(self, session: Session, task: SqlTask, columns: tuple[str, ...]) -> None:
        """Bind the admitted business shape; ``columns`` are the target's."""
        self.session, self.task = session, task
        self.business = business_columns(columns)
        names = {c.lower(): c for c in columns}
        self.key_columns = tuple(names[c.lower()] for c in task.merge_key)
        self.contract = contract(task, self.business)
        self.states: dict[str, RowProtection] = {}
        self.stamps: dict[str, str | None] = {}
        self.prevented_rows = self.prevented_values = 0
        self.row_lock = False
        self.business_changes = False
        self.mutating_rows = 0
        self.request: ProtectionRequest | None = None
        self.request_id: str | None = None
        self.unlocking: set[str] = set()
        self.locking: dict[str, frozenset[str]] = {}
        self.supplied: dict[str, frozenset[str]] = {}
        self.rejected_rows = 0
        self.activating = False

    def know(self, key: str, state: RowProtection, hashes: Mapping[str, object]) -> None:
        """Remember a target row's state, with a cell for each value that has none yet."""
        for column in self.business:
            state.cells.setdefault(
                column,
                {
                    "value_hash": hashes[column],
                    "locked": False,
                    "writer": None,
                    "writer_kind": None,
                    "actor": None,
                    "actor_kind": None,
                    "happened_at": self.request.now.isoformat() if self.request else None,
                    "request_id": None,
                    "reason": "",
                    "revision": 0,
                },
            )
        self.states[key] = state

    def advance(
        self,
        incoming: Sequence[Mapping[str, Any]],
        changed: dict[str, dict[str, str]],
        request: ProtectionRequest,
    ) -> list[tuple[str, str, str | None]]:
        """Return each incoming key's next state and the request that wrote it last."""
        metadata = []
        for row in incoming:
            key = str(row["key_hash"])
            state = self.states.get(key) or RowProtection(self.contract)
            if key in changed:
                assert self.request_id is not None
                operation = replace(request, request_id=self.request_id)
                if key in self.unlocking:
                    operation = replace(
                        operation, reason=f"upload {request.upload_id}: LOCK_LEVEL=NONE"
                    )
                    state.unlocked((), operation)
                state.changed(changed[key], operation, lock=self.locking[key])
            metadata.append(
                (key, state.encoded(), self.request_id if key in changed else self.stamps.get(key))
            )
        return metadata

    def pending(self, events: list[ProtectionEvent]) -> str:
        """Append bounded hash-only intent before the warehouse mutation."""
        from etl_craft.handlers.protection_recovery import pending

        store = self.session.protection_store
        assert store is not None
        request = pending(
            store,
            self.session.target,
            events,
            self.session.protection_requests,
            self.request.upload_id if self.request else None,
        )
        assert request is not None
        return request


def invalid_keys_error(target: str, invalid: int) -> SqlGuardError:
    """Refuse to protect rows that their business key does not tell apart."""
    return SqlGuardError(
        f"{target}: {invalid} NULL or duplicate "
        "current business keys; expected unique non-NULL "
        "keys; repair the target before protection"
    )


def drift_error(target: str) -> SqlGuardError:
    """Refuse rows someone changed without etl-craft."""
    return SqlGuardError(
        f"{target}: unobserved warehouse writes "
        "differ from the in-row fingerprint; expected authenticated "
        "writers; restore a consistent backup and route "
        "outside writers through the service"
    )
