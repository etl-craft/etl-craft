"""Lookups the catalog's pages ask per pipeline, run and table, built once per catalog.

Document assembly asks per page; scanning every task, trigger link and edge for each page grows
with the square of the project's size. Every lookup keeps the catalog's own order.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import chain
from typing import TYPE_CHECKING

from etl_craft.core.enums import Handler
from etl_craft.engine.repository.triggers import TriggerLink
from etl_craft.handlers.run_pipeline import read_trigger

if TYPE_CHECKING:
    from etl_craft.handlers.run_pipeline import Trigger
    from etl_craft.services.catalog.collect import Catalog, TableEdge, TaskAsset
    from etl_craft.services.lineage import Edge


@dataclass(frozen=True)
class CatalogLookups:
    """Trigger references and links by pipeline and run; edges by table, as catalog positions."""

    referencing: dict[str, list[TaskAsset]]
    """Tasks whose ``TRIGGER_PIPELINE_CODE`` names the pipeline."""
    edges: list[tuple[str, TaskAsset, Trigger]]
    """Every ``RUN_PIPELINE`` task with its trigger."""
    edges_by_pipeline: dict[str, list[tuple[str, TaskAsset, Trigger]]]
    """The edges whose parent or target is the pipeline."""
    links_by_pipeline: dict[str, list[TriggerLink]]
    """Links whose parent or child run belongs to the pipeline."""
    links_by_run: dict[int, list[TriggerLink]]
    """Links whose parent or child is the run."""
    column_edges_by_target: dict[str, list[int]]
    """Positions in ``column_edges`` of the edges into each table."""
    table_edges_by_source: dict[str, list[int]]
    """Positions in ``table_edges`` of the edges out of each table."""
    upstream: dict[str, set[str]]
    """The tables each table is made from."""
    downstream: dict[str, set[str]]
    """The tables made from each table."""

    def column_edges_into(self, catalog: Catalog, tables: Iterable[str]) -> list[Edge]:
        """Return the column edges into any of ``tables``, in catalog order."""
        found = (self.column_edges_by_target.get(table, []) for table in tables)
        return [catalog.column_edges[i] for i in sorted(chain.from_iterable(found))]

    def table_edges_from(self, catalog: Catalog, tables: Iterable[str]) -> list[TableEdge]:
        """Return the table edges out of any of ``tables``, in catalog order."""
        found = (self.table_edges_by_source.get(table, []) for table in tables)
        return [catalog.table_edges[i] for i in sorted(chain.from_iterable(found))]

    @classmethod
    def of(cls, catalog: Catalog) -> CatalogLookups:
        """Index ``catalog`` in one pass over its tasks, trigger links and edges."""
        referencing: dict[str, list[TaskAsset]] = defaultdict(list)
        edges = []
        edges_by_pipeline: dict[str, list[tuple[str, TaskAsset, Trigger]]] = defaultdict(list)
        for label, task in catalog.tasks.items():
            if target := task.params.get("TRIGGER_PIPELINE_CODE"):
                referencing[target].append(task)
            if task.row.handler != Handler.RUN_PIPELINE:
                continue
            edge = (label, task, read_trigger(task.params))
            edges.append(edge)
            for code in dict.fromkeys((task.row.pipeline_code, edge[2].pipeline_code)):
                edges_by_pipeline[code].append(edge)
        links_by_pipeline: dict[str, list[TriggerLink]] = defaultdict(list)
        links_by_run: dict[int, list[TriggerLink]] = defaultdict(list)
        for link in catalog.trigger_links:
            for code in dict.fromkeys((link.parent_code, link.child_code)):
                links_by_pipeline[code].append(link)
            for run in dict.fromkeys((link.child_run_id, link.parent_run_id)):
                links_by_run[run].append(link)
        by_target: dict[str, list[int]] = defaultdict(list)
        for position, column_edge in enumerate(catalog.column_edges):
            by_target[column_edge.target_object].append(position)
        by_source: dict[str, list[int]] = defaultdict(list)
        upstream: dict[str, set[str]] = {}
        downstream: dict[str, set[str]] = {}
        for position, table_edge in enumerate(catalog.table_edges):
            by_source[table_edge.source].append(position)
            upstream.setdefault(table_edge.target, set()).add(table_edge.source)
            downstream.setdefault(table_edge.source, set()).add(table_edge.target)
        return cls(
            dict(referencing),
            edges,
            dict(edges_by_pipeline),
            dict(links_by_pipeline),
            dict(links_by_run),
            dict(by_target),
            dict(by_source),
            upstream,
            downstream,
        )
