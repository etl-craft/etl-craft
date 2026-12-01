"""The catalog's trigger index answers exactly what the full scans it replaced answered."""

from types import SimpleNamespace

import pytest

from etl_craft.core.enums import Handler
from etl_craft.engine.repository.triggers import TriggerLink
from etl_craft.handlers.run_pipeline import read_trigger
from etl_craft.services.catalog.lookups import CatalogLookups
from etl_craft.services.catalog.trigger_html import trigger_edges

pytestmark = pytest.mark.unit

PIPELINES = ("A", "B", "C", "D", "E")


def task(pipeline, code, handler=Handler.RUN_PIPELINE, **params):
    row = SimpleNamespace(pipeline_code=pipeline, task_code=code, handler=handler)
    return SimpleNamespace(row=row, params=params, label=f"{pipeline}.{code}")


def scene():
    tasks = [
        task("A", "first", TRIGGER_PIPELINE_CODE="C"),
        task("A", "second", TRIGGER_PIPELINE_CODE="C", TRIGGER_MODE="DETACH"),
        task("B", "again", TRIGGER_PIPELINE_CODE="C"),
        task("B", "itself", TRIGGER_PIPELINE_CODE="B"),
        task("D", "load", Handler.SQL),
        # A parameter on another handler still counts as a reference, as it always did.
        task("E", "stray", Handler.PYTHON, TRIGGER_PIPELINE_CODE="A"),
    ]
    links = [
        TriggerLink(11, "C", 101, 1, "A", "first"),
        TriggerLink(12, "C", 102, 1, "A", "second"),
        TriggerLink(13, "C", 103, 2, "B", "again"),
        TriggerLink(14, "B", 104, 2, "B", "itself"),
        TriggerLink(15, "C", 105, 11, "C", "again"),
    ]
    catalog = SimpleNamespace(
        tasks={t.label: t for t in tasks}, trigger_links=links, column_edges=[], table_edges=[]
    )
    catalog.lookups = CatalogLookups.of(catalog)
    return catalog


def scanned_edges(catalog, code=None, root=""):
    """The full scan ``trigger_edges`` made before the index, kept here as the reference."""
    from etl_craft.services.catalog.html import escape, pipeline_url, task_url

    edges = []
    for label, item in catalog.tasks.items():
        if item.row.handler != Handler.RUN_PIPELINE:
            continue
        trigger = read_trigger(item.params)
        parent, target = item.row.pipeline_code, trigger.pipeline_code
        if code is not None and code not in {parent, target}:
            continue
        edges.append(
            '<li class="trigger-edge">'
            f'<a href="{root}{escape(pipeline_url(parent))}">{escape(parent)}</a> '
            f'<span aria-label="triggers in {trigger.mode} mode">→ {trigger.mode} →</span> '
            f'<a href="{root}{escape(pipeline_url(target))}">{escape(target)}</a> '
            f'(task <a href="{root}{escape(task_url(label))}">{escape(label)}</a>)</li>'
        )
    return "<h2>Pipeline triggers</h2><ul>" + "".join(edges) + "</ul>" if edges else ""


def test_indexed_lookups_equal_the_full_scans_for_every_pipeline_and_run():
    catalog = scene()
    index = catalog.lookups
    for code in PIPELINES:
        assert index.referencing.get(code, []) == [
            t for t in catalog.tasks.values() if t.params.get("TRIGGER_PIPELINE_CODE") == code
        ]
        assert index.links_by_pipeline.get(code, []) == [
            link for link in catalog.trigger_links if code in {link.parent_code, link.child_code}
        ]
        assert trigger_edges(catalog, code, root="../") == scanned_edges(catalog, code, "../")
    assert trigger_edges(catalog) == scanned_edges(catalog)
    runs = {r for link in catalog.trigger_links for r in (link.child_run_id, link.parent_run_id)}
    for run in runs | {99}:
        assert index.links_by_run.get(run, []) == [
            link for link in catalog.trigger_links if run in {link.child_run_id, link.parent_run_id}
        ]
    # Several triggers of one target, a pipeline without any, and one that triggers itself.
    assert [t.label for t in index.referencing["C"]] == ["A.first", "A.second", "B.again"]
    assert "D" not in index.referencing and trigger_edges(catalog, "D") == ""
    assert [label for label, _, _ in index.edges_by_pipeline["B"]] == ["B.again", "B.itself"]


def test_edge_lookups_equal_the_full_scans_and_keep_catalog_order():
    column = [
        SimpleNamespace(target_object=t, target_column=c, source_object=s)
        for t, c, s in (
            ("dm.fact", "id", "src.a"),
            ("dm.dim", "id", "src.b"),
            ("dm.fact", "name", None),
            ("dm.fact", "id", "src.c"),
        )
    ]
    table = [
        SimpleNamespace(source=s, target=t, task="P.t")
        for s, t in (("src.a", "dm.fact"), ("src.b", "dm.dim"), ("src.a", "dm.dim"))
    ]
    catalog = SimpleNamespace(tasks={}, trigger_links=[], column_edges=column, table_edges=table)
    lookups = CatalogLookups.of(catalog)
    for chosen in ({"dm.fact"}, {"dm.dim", "dm.fact"}, {"nothing"}, set()):
        assert lookups.column_edges_into(catalog, chosen) == [
            e for e in column if e.target_object in chosen
        ]
    for chosen in ({"src.a"}, {"src.a", "src.b"}, set()):
        assert lookups.table_edges_from(catalog, chosen) == [e for e in table if e.source in chosen]
    assert lookups.upstream == {"dm.fact": {"src.a"}, "dm.dim": {"src.a", "src.b"}}
    assert lookups.downstream == {"src.a": {"dm.fact", "dm.dim"}, "src.b": {"dm.dim"}}
