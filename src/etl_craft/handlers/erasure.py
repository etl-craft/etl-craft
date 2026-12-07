"""Idempotent, upstream-first deletion of explicitly registered direct identifiers."""

from __future__ import annotations

import json
from contextlib import nullcontext
from dataclasses import dataclass, replace
from graphlib import CycleError, TopologicalSorter
from hashlib import sha256

from sqlalchemy.engine import Engine

from etl_craft.config import ConnectorConfig
from etl_craft.config.targets import active_catalog
from etl_craft.core.definitions import using
from etl_craft.core.enums import Handler, IcebergMaintenance, ScriptKind, SqlAction
from etl_craft.core.erasure import (
    ErasedTable,
    ErasureEntry,
    ErasureFilter,
    ErasureReport,
    ErasureSelection,
    HostErasure,
    Unfollowed,
)
from etl_craft.core.errors import HandlerError
from etl_craft.core.faults import fault_point
from etl_craft.core.redaction import mask_text, registering
from etl_craft.dialects.business_rules import quote_output_key
from etl_craft.dialects.warehouse.erasure import old_versions, resolved_column, selection_columns
from etl_craft.engine import locks
from etl_craft.engine.project_scope import configured_project
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.normalization import object_identity
from etl_craft.engine.repository.tasks import fetch_all_task_parameters
from etl_craft.engine.task_store import TaskStore
from etl_craft.handlers.erasure_delete import count_or_delete
from etl_craft.handlers.erasure_lineage import boundaries, project_graph
from etl_craft.handlers.lineage import COPY, TaskLineage, collect, table_name
from etl_craft.handlers.resources import LocalLocker
from etl_craft.handlers.sql.spec import WRITERS
from etl_craft.warehouse.connection import open_warehouse, warehouse_dialect, warehouse_task


def secret(config: ConnectorConfig) -> str:
    """Use the project secret shared with protection history."""
    from etl_craft.config.privacy import privacy_secret

    return privacy_secret(config)


def identity(config: ConnectorConfig, table: str, *, stored: bool = False) -> str:
    """Resolve identifiers with the warehouse's case and quoting rules."""
    dialect = warehouse_dialect(config).sqlglot_dialect
    if stored:
        table = ".".join(quote_output_key(part, dialect) for part in table.split("."))
    try:
        parts = object_identity(
            table, active_catalog(config), warehouse_dialect(config).sqlglot_dialect
        )
    except ValueError:
        raise HandlerError(
            f"table {table!r}: expected schema.table or catalog.schema.table; correct --table"
        ) from None
    return ".".join(str(part) for part in parts)


def _managed(engine: Engine, config: ConnectorConfig) -> set[str]:
    with engine.connect() as conn:
        params = fetch_all_task_parameters(conn, Handler.SQL)
        ingestion = fetch_all_task_parameters(conn, Handler.PYTHON)
    managed = {
        identity(config, p["TARGET_OBJECT"])
        for p in params.values()
        if p.get("TARGET_OBJECT") and p.get("SQL_ACTION") in WRITERS | {SqlAction.SETUP_TABLE}
    }
    # Ingestion targets are managed entry points, but are opaque when reached downstream.
    for p in ingestion.values():
        if p.get("TARGET_OBJECT") and p.get("SCRIPT_KIND") == ScriptKind.INGESTION:
            managed.add(identity(config, p["TARGET_OBJECT"], stored=True))
    return managed


def _table(config: ConnectorConfig, value: str, managed: set[str]) -> str:
    canonical = identity(config, value)
    matches = [table for table in managed if table.lower() == canonical.lower()]
    if len(matches) > 1:
        raise HandlerError(
            f"table {value}: case-distinct lineage targets {matches}; expected one unambiguous "
            "warehouse identity; give these targets distinct names before erasing"
        )
    return matches[0] if matches else canonical


@dataclass(frozen=True)
class Coverage:
    """One pinned project graph shared by every entry in an apply."""

    lineages: list[TaskLineage]
    managed: set[str]
    aggregates: set[str]


_COVERAGE: dict[str, Coverage] = {}


def _canonical(text: str) -> str:
    """Order each table's rows: a run pins its own pipeline's rows last, which changes nothing."""
    data = json.loads(text)
    return json.dumps(
        {
            name: sorted(json.dumps(row, sort_keys=True) for row in table["rows"])
            if isinstance(table, dict)
            else table
            for name, table in data.items()
        },
        sort_keys=True,
    )


def project_coverage(engine: Engine, config: ConnectorConfig) -> Coverage:
    """Build the pinned project graph shared by every entry in an erasure pass.

    Tracing takes seconds and every SQL write asks for it while a key is erased, so the result
    is kept per process for the same pinned definition, task SQL and script lineage.
    """
    graph, scripts = project_graph(engine, config)
    key = sha256(
        "\0".join(
            (engine.url.render_as_string(), config.project, _canonical(graph.text), repr(scripts))
        ).encode()
    ).hexdigest()
    if key in _COVERAGE:
        return _COVERAGE[key]
    with using(graph):
        lineages = [
            scripts.get(t.task, t) for t in collect(engine, config, reparse=True, record=False)
        ]
        managed = _managed(engine, config)
        opaque_tasks, aggregates = boundaries(engine, config)
        lineages.extend(opaque_tasks)
    if len(_COVERAGE) >= 8:
        _COVERAGE.clear()
    _COVERAGE[key] = Coverage(lineages, managed, aggregates)
    return _COVERAGE[key]


def coverage(
    config: ConnectorConfig, entry: ErasureEntry, graph: Coverage
) -> tuple[list[tuple[str, str]], list[Unfollowed]]:
    """Follow only direct-copy edges; do not cross opaque writers or expression boundaries."""
    catalog = active_catalog(config)
    lineages, managed, aggregates = graph.lineages, graph.managed, graph.aggregates
    if entry.table not in managed:
        return [], [Unfollowed(entry.table, "Team-written or unmanaged table; no managed writer.")]
    _table(config, entry.table, managed)
    start = (table_name(entry.table.split("."), catalog), entry.column.lower())
    queue = [start]
    seen = {start}
    reached = []
    parents: dict[tuple[str, str], set[tuple[str, str]]] = {start: set()}
    blocked: dict[str, Unfollowed] = {}
    while queue:
        source, column = queue.pop(0)
        qualified = entry.table if (source, column) == start else _table(config, source, managed)
        if qualified not in managed:
            blocked[qualified] = Unfollowed(
                qualified, "Team-written or unmanaged table; etl-craft does not own its writes."
            )
            continue
        reached.append((qualified, column))
        for lineage in lineages:
            if source not in lineage.sources:
                continue
            target = lineage.target_object
            if not target:
                for opaque in lineage.targets:
                    name = _table(config, opaque, managed)
                    blocked[name] = Unfollowed(
                        name, lineage.error or "Unmanaged SQL_SCRIPT target."
                    )
                continue
            target_id = _table(config, target, managed)
            edges = [
                e for e in lineage.edges if e.source_object == source and e.source_column == column
            ]
            copies = [
                e
                for e in edges
                if e.transformation == COPY
                and table_name(target.split("."), catalog) not in aggregates
            ]
            if target_id not in managed or lineage.error or not copies or len(copies) != len(edges):
                blocked[target_id] = Unfollowed(
                    target_id,
                    lineage.error
                    or (
                        "Expression, hash, aggregate, surrogate key or opaque writer "
                        "prevents direct pass-through."
                    ),
                )
            for edge in copies:
                node = (edge.target_object, edge.target_column)
                if target_id in managed:
                    parents.setdefault(node, set()).add((source, column))
                if target_id in managed and node not in seen:
                    seen.add(node)
                    queue.append(node)
    return _ordered(config, entry, reached, parents), list(blocked.values())


def _ordered(
    config: ConnectorConfig,
    entry: ErasureEntry,
    reached: list[tuple[str, str]],
    parents: dict[tuple[str, str], set[tuple[str, str]]],
) -> list[tuple[str, str]]:
    table_parents: dict[str, set[str]] = {}
    for (table, _), sources in parents.items():
        table_parents.setdefault(table, set()).update(
            source for source, _ in sources if source != table
        )
    try:
        ordered = list(TopologicalSorter(table_parents).static_order())
    except CycleError:
        raise HandlerError(
            f"{entry.table}.{entry.column}: cyclic lineage found; expected upstream-first "
            "erasure order; correct the task sources and dependencies before erasing"
        ) from None
    allowed = set(reached)
    native = {table.lower(): table for table, _ in reached}
    reached = [
        (native[identity(config, t).lower()], c)
        for t in ordered
        for table, c in sorted(allowed)
        if identity(config, t).lower() == table.lower()
    ]
    return reached


def _selections(
    entry: ErasureEntry,
    reached: list[tuple[str, str]],
    graph: Coverage,
    unfollowed: list[Unfollowed],
) -> list[ErasureSelection]:
    grouped: dict[str, list[str]] = {}
    for table, column in reached:
        grouped.setdefault(table, []).append(column)
    excluded = graph.managed | {boundary.table for boundary in unfollowed}
    selections = []
    for table, selected in grouped.items():
        parent = table.removesuffix("__rejects") if table.endswith("__rejects") else None
        selections.append(ErasureSelection(replace(entry, table=table), tuple(selected), parent))
        rejected = table + "__rejects"
        if rejected not in excluded:
            selections.append(
                ErasureSelection(
                    replace(entry, table=rejected), tuple(selected), table, optional=True
                )
            )
    return selections


def active_entries(engine: Engine) -> tuple[ErasureEntry, ...]:
    """Read the project's active register entries, with their private keys."""
    with engine.connect() as conn:
        return tuple(
            ErasureEntry(r.table_name, r.column_name, r.subject_key, r.key_hmac)
            for r in conn.execute(statement(conn, "erasure_entries"), {"all_entries": False})
        )


def write_filters(
    engine: Engine, config: ConnectorConfig, target: str, entries: tuple[ErasureEntry, ...]
) -> tuple[ErasureFilter, ...]:
    """Name each column of ``target`` that carries one of ``entries``, with its keys.

    Coverage follows the same direct-copy lineage as erasure itself, so a writer filters
    exactly the columns an erasure would delete from.
    """
    wanted = identity(config, target).lower()
    keys: dict[str, list[str]] = {}
    graph = project_coverage(engine, config)
    for entry in entries:
        reached, _ = coverage(config, entry, graph)
        for table, column in reached:
            if identity(config, table).lower() == wanted:
                keys.setdefault(column, []).append(entry.value)
    return tuple(
        ErasureFilter(column, tuple(dict.fromkeys(values))) for column, values in keys.items()
    )


@configured_project
def apply_entries(
    engine: Engine,
    config: ConnectorConfig,
    entries: tuple[ErasureEntry, ...],
    *,
    dry_run: bool = False,
    store: TaskStore | None = None,
    only: str | None = None,
) -> ErasureReport:
    """Preflight all coverage before deleting, then commit tables in upstream-first order.

    ``only`` restricts deletion to one table a script just wrote; its rejects are not written.
    """
    from etl_craft.engine.privacy import check

    with engine.connect() as conn:
        check(conn, config)
    hmac_secret = secret(config)
    tables, boundaries = [], {}
    with registering(hmac_secret, *(e.value for e in entries)):
        graph = project_coverage(engine, config) if entries else None
        plans = (
            [] if graph is None else [(entry, *coverage(config, entry, graph)) for entry in entries]
        )
        with (
            warehouse_task(),
            open_warehouse(config, LocalLocker(engine, config), hide_parameters=True) as warehouse,
        ):
            for entry, reached, unfollowed in plans:
                check_column(warehouse, config, entry.table, entry.column)
                reached[:] = [
                    (target, check_column(warehouse, config, target, column, lineage=True))
                    for target, column in reached
                ]
                assert graph is not None
                for selection in _selections(entry, reached, graph, unfollowed):
                    selection_columns(warehouse, warehouse_dialect(config), selection)
        for entry, reached, unfollowed in plans:
            assert graph is not None
            for selection in _selections(entry, reached, graph, unfollowed):
                name = selection.entry.table
                if only is not None and identity(config, name).lower() != only.lower():
                    continue
                locker = store or LocalLocker(engine, config)
                with (
                    locks.target(selection.parent, active_catalog(config)).hold(locker)
                    if selection.parent
                    else nullcontext(),
                    locks.target(name, active_catalog(config)).hold(locker),
                    warehouse_task(),
                    open_warehouse(config, locker, hide_parameters=True) as warehouse,
                ):
                    if store is not None:
                        store.state()
                    count = count_or_delete(
                        engine, warehouse, config, selection, dry_run=dry_run, store=store
                    )
                    if count is not None:
                        tables.append(
                            ErasedTable(
                                mask_text(name),
                                mask_text("|".join(selection.columns)),
                                entry.key_hmac,
                                count,
                                *_retention(engine, config, warehouse, name),
                            )
                        )
                if not dry_run:
                    fault_point("erasure.after_table")
            boundaries.update({b.table: _masked(b) for b in unfollowed})
    return ErasureReport(tuple(tables), tuple(boundaries.values()), dry_run)


def _masked(boundary: Unfollowed) -> Unfollowed:
    """Mask registered keys in a boundary's table, reason and remedy."""
    return replace(
        boundary,
        table=mask_text(boundary.table),
        reason=mask_text(boundary.reason),
        remedy=mask_text(boundary.remedy),
    )


def _retention(
    engine: Engine, config: ConnectorConfig, warehouse: Engine, table: str
) -> tuple[str | None, bool | None, str | None]:
    """State where erased rows stay readable and what bounds them; never expire anything."""
    dialect = warehouse_dialect(config)
    with warehouse.connect() as conn:
        native = dialect.erasure_table(conn, table)
        found = old_versions(dialect, dialect.existing_table_format(conn, native))
    if found is None:
        return None, None, None
    days = _expiry_days(engine, config, table)
    if days is not None:
        text = (
            f"Erased rows stay readable in {found.kept_in} until etl-craft maintenance expires "
            f"snapshots older than {days} days (SNAPSHOT_RETENTION_DAYS)."
        )
    elif found.warehouse_bound:
        text = (
            f"Erased rows stay readable in {found.kept_in}, bounded by {found.warehouse_bound}; "
            f"to shorten it, {found.remedy}."
        )
    else:
        text = (
            f"Erased rows stay readable in {found.kept_in} until they expire, and no expiry "
            f"bound is configured; {found.remedy}."
        )
    return found.kept_in, days is not None or found.warehouse_bound is not None, text


def _expiry_days(engine: Engine, config: ConnectorConfig, table: str) -> int | None:
    """Return the table's SNAPSHOT_RETENTION_DAYS when etl-craft maintenance enforces it."""
    wanted = identity(config, table).lower()
    with engine.connect() as conn:
        rows = conn.execute(statement(conn, "retention_warehouse_targets")).all()
    for row in rows:
        name = ".".join(p for p in (row.catalog_name, row.schema_name, row.table_name) if p)
        days = row.snapshot_retention_days
        if (
            days is not None
            and identity(config, name).lower() == wanted
            and warehouse_dialect(config).retention_maintenance(
                name, IcebergMaintenance.EXPIRE_SNAPSHOTS, days
            )
            is not None
        ):
            return int(days)
    return None


def check_column(
    warehouse: Engine, config: ConnectorConfig, table: str, column: str, *, lineage: bool = False
) -> str:
    """Refuse unknown or ambiguous objects without sampling personal values."""
    return resolved_column(warehouse, warehouse_dialect(config), table, column, lineage=lineage)


def store_filters(store: TaskStore, target: str) -> tuple[ErasureFilter, ...]:
    """Return the attempt's target filters: computed here locally, by the host for agents."""
    from etl_craft.engine.task_store import LocalTaskStore

    if not isinstance(store, LocalTaskStore):
        if not isinstance(store, HostErasure):
            raise HandlerError(f"{target}: this task store cannot reach erasure; run the task")
        return store.erasure_filters(target)
    with using(store.definition):
        entries = active_entries(store.engine)
    if not entries:
        return ()
    # Admitted only when there are keys to give: an empty answer reveals nothing.
    store.admit_target(target)
    with using(store.definition):
        return write_filters(store.engine, store.config, target, entries)


def store_erase_written(store: TaskStore, target: str) -> ErasureReport:
    """Delete erased keys a script wrote: here locally, by the host for agents."""
    from etl_craft.engine.task_store import LocalTaskStore

    if not isinstance(store, LocalTaskStore):
        if not isinstance(store, HostErasure):
            raise HandlerError(f"{target}: this task store cannot reach erasure; run the task")
        return store.erase_written(target)
    with using(store.definition):
        entries = active_entries(store.engine)
    if not entries:
        return ErasureReport()
    store.admit_target(target)
    with using(store.definition):
        return apply_entries(
            store.engine, store.config, entries, store=store, only=identity(store.config, target)
        )
