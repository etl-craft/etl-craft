"""Exact row-change and upload lock intents, computed from effective staged hashes."""

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from etl_craft.core.enums import ActorKind
from etl_craft.core.enums_protection import ProtectionKind
from etl_craft.core.enums_uploads import LockLevel
from etl_craft.core.protection import MAX_PROTECTION_COLUMNS, ProtectionEvent
from etl_craft.core.protection_state import ProtectionRequest, RowProtection

if TYPE_CHECKING:
    from etl_craft.handlers.sql.protection_guard import ProtectionGuard


def plan(
    guard: "ProtectionGuard", incoming: Sequence[Mapping[str, Any]], request: ProtectionRequest
) -> tuple[list[ProtectionEvent], dict[str, dict[str, str]]]:
    """Record writes and lock-only changes together before their one target MERGE."""
    events: list[ProtectionEvent] = []
    changed = {}
    guard.unlocking.clear()
    guard.locking.clear()
    guard.mutating_rows = sum(bool(row["mutating"]) for row in incoming)
    guard.business_changes = bool(guard.mutating_rows)
    for row in incoming:
        key = str(row["key_hash"])
        hashes = {c: str(row[f"cell_{i}"]) for i, c in enumerate(guard.business)}
        old = guard.states.get(key)
        names = tuple(
            c for c, h in hashes.items() if old is None or old.cells[c].get("value_hash") != h
        )
        if (
            request.upload_id is not None
            and request.actor.kind == ActorKind.USER
            and row["lock_level"] == LockLevel.NONE
        ):
            guard.unlocking.add(key)
        guard.locking[key] = _locks(guard, key, names, request, row["lock_level"])
        row_events = _row_events(guard, old, row, hashes, names)
        if row_events:
            changed[key] = hashes
            events.append(
                ProtectionEvent(
                    ProtectionKind.KEY,
                    key,
                    guard.key_columns,
                    tuple(hashes.get(c.lower()) for c in guard.key_columns),
                )
            )
            events.extend(row_events)
    return events, changed


def _locks(
    guard: "ProtectionGuard",
    key: str,
    changed: tuple[str, ...],
    request: ProtectionRequest,
    level: str | None,
) -> frozenset[str]:
    """Name the cells this write locks; ``*`` is the whole row."""
    if request.actor.kind != ActorKind.USER or key in guard.unlocking:
        return frozenset()
    if request.upload_id is None:
        if key not in guard.states:
            return frozenset({"*"})
        return frozenset({*changed, "*"} if guard.row_lock else changed)
    if level == LockLevel.ROW:
        return frozenset({"*"})
    return guard.supplied.get(key, frozenset(guard.business))


def _row_events(
    guard: "ProtectionGuard",
    old: RowProtection | None,
    row: Mapping[str, Any],
    hashes: dict[str, str],
    changed: tuple[str, ...],
) -> list[ProtectionEvent]:
    key = str(row["key_hash"])
    locks = guard.locking[key]
    held = {c for c, cell in old.cells.items() if cell.get("locked")} if old else set()
    locked = tuple(c for c in hashes if c in locks and (c in changed or c not in held))
    written = tuple(c for c in changed if c not in locks)
    events = [
        ProtectionEvent(kind, key, names, tuple(hashes[c] for c in names))
        for kind, names in ((ProtectionKind.LOCK, locked), (ProtectionKind.WRITE, written))
        if names
    ]
    if not events and (guard.activating or row["mutating"]):
        kind = ProtectionKind.VERSION if row["mutating"] else ProtectionKind.ENABLE
        events.append(
            ProtectionEvent(kind, key, guard.key_columns, (None,) * len(guard.key_columns))
        )
    if "*" in locks and "*" not in held:
        events.append(ProtectionEvent(ProtectionKind.LOCK, key, ("*",), (None,)))
    if key in guard.unlocking:
        events.extend(_release_events(key, hashes, old))
    return events


def _release_events(
    key: str, hashes: dict[str, str], old: RowProtection | None
) -> list[ProtectionEvent]:
    columns = (*hashes, "*")
    events = []
    for start in range(0, len(columns), MAX_PROTECTION_COLUMNS):
        names = columns[start : start + MAX_PROTECTION_COLUMNS]
        values = tuple(
            str(value)
            if (value := old.cells.get(c, {}).get("value_hash") if old else None) is not None
            else None
            for c in names
        )
        events.append(ProtectionEvent(ProtectionKind.UNLOCK, key, names, values))
    return events
