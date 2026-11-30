"""Explicit parent/child audit links bounded to the runs being displayed."""

from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import bindparam
from sqlalchemy.engine import Connection

from etl_craft.core.binds import bind_batches
from etl_craft.engine.queries import statement


@dataclass(frozen=True)
class TriggerLink:
    """One immutable link from a trigger task run to its child run."""

    child_run_id: int
    child_code: str
    task_run_id: int
    parent_run_id: int
    parent_code: str
    task_code: str


def fetch_trigger_links(
    conn: Connection, run_ids: Sequence[int], *, project_only: bool = False
) -> list[TriggerLink]:
    """Read only links touching the requested run detail or bounded catalog history."""
    if not run_ids:
        return []
    query = statement(conn, "trigger_links").bindparams(bindparam("run_ids", expanding=True))
    links = {}
    for batch in bind_batches(run_ids):
        for row in conn.execute(query, {"run_ids": batch, "project_only": project_only}):
            link = TriggerLink(**row._mapping)
            links[link.child_run_id] = link
    return [links[key] for key in sorted(links)]
