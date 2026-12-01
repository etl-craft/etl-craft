"""Which SQL tasks lineage traces, and in what order.

``upstream_tasks`` keeps one pipeline's tasks and, transitively, the writers they depend on.

A task's lineage reads only the source contracts and the output of the tasks that write the
tables its SELECT reads, so tracing that closure gives exactly the result a whole-project trace
gives for the pipeline's tasks.
"""

from __future__ import annotations

from collections import defaultdict
from contextlib import nullcontext
from typing import TYPE_CHECKING

from sqlalchemy.engine import Connection, Engine

from etl_craft.config import ConnectorConfig
from etl_craft.core.enums import WITHOUT_SELECT, RefreshType, SqlAction
from etl_craft.core.errors import EtlCraftError
from etl_craft.engine.repository.validation import fetch_task_dependency_edges
from etl_craft.handlers.lineage_memo import parse_facts
from etl_craft.handlers.sql.spec import resolve_select

if TYPE_CHECKING:
    from etl_craft.engine.repository.lineage import SqlTaskRef

Task = tuple["SqlTaskRef", dict[str, str]]


def upstream_tasks(tasks: list[Task], config: ConnectorConfig, pipeline_code: str) -> list[Task]:
    """Return ``pipeline_code``'s SQL tasks and every task writing a table they depend on."""
    from etl_craft.handlers.lineage import dialect_and_catalog, table_name

    dialect, catalog = dialect_and_catalog(config)
    writers: dict[str, list[Task]] = defaultdict(list)
    for task in tasks:
        if target := (task[1].get("TARGET_OBJECT") or "").strip():
            writers[table_name(target.split("."), catalog)].append(task)
    pending = [task for task in tasks if task[0].pipeline_code == pipeline_code]
    chosen = {ref.task_id for ref, _ in pending}
    while pending:
        _, params = pending.pop()
        try:
            sql, _ = resolve_select(
                config, params, pipeline_run_id=0, refresh_type=RefreshType.FULL
            )
            reads = parse_facts(sql, dialect, catalog)[0]
        except EtlCraftError:
            reads = ()
        for table in reads:
            for writer in writers.get(table, ()):
                if writer[0].task_id not in chosen:
                    chosen.add(writer[0].task_id)
                    pending.append(writer)
    return [task for task in tasks if task[0].task_id in chosen]


def ordered_tasks(
    engine: Engine | Connection,
    config: ConnectorConfig,
    tasks: list[tuple[SqlTaskRef, dict[str, str]]],
) -> tuple[list[tuple[SqlTaskRef, dict[str, str]]], set[int], set[str]]:
    """Order SQL writers by metadata and references, retaining unresolved cycles."""
    from etl_craft.handlers.lineage import dialect_and_catalog, table_name

    dialect, catalog = dialect_and_catalog(config)
    with engine.connect() if isinstance(engine, Engine) else nullcontext(engine) as conn:
        dependencies = fetch_task_dependency_edges(conn)
    writers: dict[str, set[int]] = {}
    reads: dict[int, tuple[str, ...]] = {}
    for ref, params in tasks:
        action = (params.get("SQL_ACTION") or "").upper()
        target = (params.get("TARGET_OBJECT") or "").strip()
        if target and action not in (*WITHOUT_SELECT, SqlAction.DELETE_ROWS):
            writers.setdefault(table_name(target.split("."), catalog), set()).add(ref.task_id)
        try:
            sql, _ = resolve_select(
                config, params, pipeline_run_id=0, refresh_type=RefreshType.FULL
            )
            reads[ref.task_id] = parse_facts(sql, dialect, catalog)[0]
        except EtlCraftError:
            reads[ref.task_id] = ()
    labels = {f"{ref.pipeline_code}.{ref.task_code}": ref.task_id for ref, _ in tasks}
    targets = {
        ref.task_id: table_name((params.get("TARGET_OBJECT") or "").strip().split("."), catalog)
        for ref, params in tasks
    }
    creators = {
        ref.task_id
        for ref, params in tasks
        if (params.get("SQL_ACTION") or "").upper()
        in (SqlAction.CREATE_TABLE, SqlAction.SETUP_TABLE, SqlAction.CREATE_VIEW)
    }
    before = {
        ref.task_id: {
            writer
            for source in reads[ref.task_id]
            for writer in writers.get(source, ())
            if writer != ref.task_id and (source != targets[ref.task_id] or writer in creators)
        }
        for ref, _ in tasks
    }
    for dependency in dependencies:
        task_id = labels.get(dependency.label)
        if (
            task_id is not None
            and dependency.depends_on_task_id in before
            and dependency.depends_on_task_id != task_id
        ):
            before[task_id].add(dependency.depends_on_task_id)
    ordered = []
    remaining = list(tasks)
    processed: set[int] = set()
    while remaining:
        ready = [(ref, params) for ref, params in remaining if before[ref.task_id] <= processed]
        if not ready:
            break
        ordered.extend(ready)
        processed.update(ref.task_id for ref, _ in ready)
        remaining = [(ref, params) for ref, params in remaining if ref.task_id not in processed]
    ordered.extend(remaining)
    return ordered, processed, set(writers)
