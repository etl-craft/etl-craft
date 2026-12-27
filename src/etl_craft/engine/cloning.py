"""Durable per-mirror baselines and exact-version dirty-key acknowledgements."""

import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.engine import Connection, Engine

from etl_craft.core.time import as_utc
from etl_craft.engine import locks, resource_locks
from etl_craft.engine.queries import statement

TRACKED = timedelta(days=7)
"""A mirror last refreshed longer ago is copied in full, so its recorded changes can go."""

FORGOTTEN_AT_ONCE = 10_000
"""Changes deleted per transaction, which every writer of the same audit rows waits for."""


def forget_changes(engine: Engine, now: datetime, stop: threading.Event) -> None:
    """Delete the changes recorded for mirrors that cloning stopped refreshing.

    Cloning was turned off, moved, or no longer names the table. Waiting twice ``TRACKED`` keeps
    this away from a clone that is still copying and from clocks that differ.
    """
    deleted = limit = FORGOTTEN_AT_ONCE
    while deleted == limit and not stop.is_set():
        with engine.begin() as conn:
            deleted = conn.execute(
                statement(conn, "clone_forget_changes"),
                {"cutoff": now - 2 * TRACKED, "limit": limit},
            ).rowcount


@dataclass(frozen=True)
class CloneState:
    """One resolved destination/table; no credentials are persisted."""

    mirror_id: str
    table_name: str
    holder: resource_locks.Holder | None = None
    signature: str = ""

    def fence(self, conn: Connection) -> None:
        """Hold live ownership through checkpoint publication when called by a clone."""
        if self.holder is not None:
            resource_locks.renew(conn, locks.CLONE.key, self.holder)

    def parameters(self) -> dict[str, object]:
        """Return the exact mirror/table identity for every state query."""
        return {"mirror_id": self.mirror_id, "table_name": self.table_name}

    def register(self, engine: Engine) -> bool:
        """Register before reading a full baseline so concurrent changes stay pending."""
        now = datetime.now(UTC)
        with engine.begin() as conn:
            self.fence(conn)
            conn.execute(
                statement(conn, "clone_register"),
                {
                    **self.parameters(),
                    "signature": self.signature,
                    # The whole cycle has no changes to track; its time means it finished.
                    "registered_at": None if self.table_name == "*" else now,
                    "since": now - TRACKED,
                },
            )
            row = conn.execute(statement(conn, "clone_state"), self.parameters()).one()
            return bool(row.initialized)

    def finished_since(self, engine: Engine, requested: datetime) -> bool:
        """Coalesce a request covered by a clone that completed while it waited."""
        with engine.connect() as conn:
            row = conn.execute(statement(conn, "clone_state"), self.parameters()).first()
            return (
                row is not None and row.copied_at is not None and as_utc(row.copied_at) >= requested
            )

    def pending(self, engine: Engine, after: str, limit: int) -> list[tuple[str, str]]:
        """Read a bounded page; later commits remain pending even below the page cursor."""
        with engine.connect() as conn:
            rows = conn.execute(
                statement(conn, "clone_pending"),
                {**self.parameters(), "after": after, "limit": limit},
            )
            return [(row.row_key, row.version) for row in rows]

    def acknowledge(self, engine: Engine, changes: list[tuple[str, str]]) -> None:
        """Release only versions whose mirror write committed; concurrent replacements remain."""
        if not changes:
            return
        with engine.begin() as conn:
            self.fence(conn)
            conn.execute(
                statement(conn, "clone_acknowledge"),
                [
                    {**self.parameters(), "row_key": key, "version": version}
                    for key, version in changes
                ],
            )

    def complete(self, engine: Engine, *, full_copy: bool = False) -> None:
        """Record completion and publish a full baseline only after its warehouse commit."""
        with engine.begin() as conn:
            self.fence(conn)
            params = {**self.parameters(), "now": datetime.now(UTC)}
            if full_copy:
                conn.execute(statement(conn, "clone_complete"), params)
            else:
                conn.execute(statement(conn, "clone_touch"), params)
