"""Explicit manual/release catalog load acceptance, excluded from ordinary discovery."""

import os
from math import ceil
from time import perf_counter

import pytest
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.binds import BIND_BATCH
from etl_craft.core.enums import Handler
from etl_craft.services.catalog.collect import build_catalog
from etl_craft.services.catalog.site import write_site
from fixtures.catalog_scale import IN_PREFIX, seed_catalog
from fixtures.cli_project import cli_project as cli_project

pytestmark = [pytest.mark.harness, pytest.mark.timeout(240)]


def test_large_catalog_cold_and_incremental_builds_finish_within_budget(
    engine_db, tmp_path, record_testsuite_property
):
    engine, config = engine_db.engine, engine_db.config
    with acting_as(SYSTEM_ACTOR):
        with engine.begin() as conn:
            seed_catalog(conn, prefix="LOAD", pipelines=300, tasks=10, runs=50)
        for phase in ("cold", "incremental"):
            started = perf_counter()
            catalog = build_catalog(engine, config)
            site = write_site(catalog, config, tmp_path / "catalog")
            seconds = perf_counter() - started
            record_testsuite_property(f"{engine.dialect.name}.{phase}_seconds", f"{seconds:.3f}")
            assert len(catalog.pipelines) == 300
            assert len(catalog.tasks) == 3000
            assert all(len(p.runs) == 30 for p in catalog.pipelines.values())
            assert all(len(t.runs) == 30 for t in catalog.tasks.values())
            assert site.pages >= 15_300
            assert seconds < 60, f"{engine.dialect.name} {phase}: {seconds:.3f}s exceeds 60s budget"
            sample = site.folder / "pipelines/LOAD_0.html"
            if phase == "cold":
                os.utime(sample, ns=(1_000_000_000_000_000_000, 1_000_000_000_000_000_000))
            else:
                assert sample.stat().st_mtime_ns == 1_000_000_000_000_000_000


SIZE = int(os.environ.get("ETL_CRAFT_SCALE_PIPELINES", "5000"))
"""Pipelines in the size target; each has ten SQL tasks and thirty retained runs."""


def _trigger_children(conn, prefix):
    """Give every pipeline a child run started by its own first task's latest run."""
    conn.execute(
        text(
            """INSERT INTO AUD_PIPELINES_RUN_LOG
                (PIPELINE_ID, STATUS, START_DATE, END_DATE, RUN_KEY, TRIGGER_KIND,
                 TRIGGERED_BY_TASK_RUN_ID)
            SELECT p.PIPELINE_ID, 'SUCCESS', '2026-10-02 00:00:00.000000+00:00',
                   '2026-10-02 00:00:01.000000+00:00',
                   'trigger:' || CAST(MAX(t.TASK_RUN_ID) AS VARCHAR), 'PIPELINE_TASK',
                   MAX(t.TASK_RUN_ID)
            FROM AUD_TASK_RUN_LOG t JOIN CFG_TASKS k ON k.TASK_ID = t.TASK_ID
            JOIN CFG_PIPELINES p ON p.PIPELINE_ID = k.PIPELINE_ID
            WHERE k.TASK_CODE = 'task_0' AND """
            + IN_PREFIX
            + " GROUP BY p.PIPELINE_ID"
        ),
        {"prefix": prefix},
    )


def _cold_build(engine, config, statements):
    statements.clear()
    started = perf_counter()
    catalog = build_catalog(engine, config)
    return catalog, perf_counter() - started, len(statements)


@pytest.mark.timeout(7200)
def test_one_project_at_the_size_target_builds_and_reparses_within_budget(
    cli_project, tmp_path, record_testsuite_property
):
    engine, config, dialect = cli_project.engine, cli_project.config, cli_project.engine.dialect
    # A standalone one-pipeline re-parse needs RELAXED governance; deploy re-parses in STRICT.
    relaxed = ("project", "set", "--project", "default", "--governance", "RELAXED")
    code, output = cli_project.run(*relaxed, "--reason", "size target")
    assert code == 0, output
    statements = []
    record = lambda *args: statements.append(1)  # noqa: E731
    small = SIZE // 10
    event.listen(Engine, "before_cursor_execute", record)
    try:
        with acting_as(SYSTEM_ACTOR):
            with engine.begin() as conn:
                seed_catalog(conn, prefix="SMALL", pipelines=small, tasks=10, runs=30)
                _trigger_children(conn, "SMALL")
            first, _, at_small = _cold_build(engine, config, statements)
            with engine.begin() as conn:
                seed_catalog(conn, prefix="LARGE", pipelines=SIZE - small, tasks=10, runs=30)
                _trigger_children(conn, "LARGE")
            catalog, cold, at_size = _cold_build(engine, config, statements)
            started = perf_counter()
            site = write_site(catalog, config, tmp_path / "catalog")
            cold += perf_counter() - started
            started = perf_counter()
            write_site(build_catalog(engine, config), config, tmp_path / "catalog")
            warm = perf_counter() - started
    finally:
        event.remove(Engine, "before_cursor_execute", record)
    assert len(catalog.pipelines) == SIZE + 1 and len(catalog.tasks) == SIZE * 10 + 1
    assert catalog.trigger_links and site.pages > SIZE * 10

    def batches(built, parsed):
        runs = sum(len(p.runs) for p in built.pipelines.values())
        sql = sum(task.row.handler == Handler.SQL for task in built.tasks.values())
        # Confirmed lineage keys, cache rows replaced for newly parsed tasks, and trigger links.
        return sum(ceil(count / BIND_BATCH) for count in (sql, parsed, runs))

    growth = batches(catalog, (SIZE - small) * 10) - batches(first, small * 10)
    timings = {"cold_build_seconds": cold, "warm_rebuild_seconds": warm}
    for command in (
        ("pipelines", "re-parse", "--pipeline", "LARGE_0"),
        ("lineage", "--re-parse"),
        ("validate",),
        ("config", "export", "--force"),
        ("deploy",),
    ):
        started = perf_counter()
        code, output = cli_project.run(*command, timeout=1800)
        timings[f"{command[0]}_{command[1] if len(command) > 1 else 'all'}_seconds"] = (
            perf_counter() - started
        )
        assert code == 0, (command, output[-3000:])
    for name, value in {
        "pipelines": SIZE,
        "tasks": SIZE * 10,
        "cold_statements_at_tenth": at_small,
        "cold_statements_at_size": at_size,
        "statement_growth_expected": growth,
        **{key: round(value, 3) for key, value in timings.items()},
    }.items():
        record_testsuite_property(f"{dialect.name}.{name}", str(value))
    assert at_size - at_small == growth, (at_small, at_size, growth)
    # Budgets: the measured builds (SQLite cold 290 s, warm 265 s) plus 25%. Incremental catalog
    # assembly, which would bring the warm rebuild near 60 s, is planned after 0.9.0.
    assert cold <= 365, f"{dialect.name} cold build {cold:.1f}s exceeds 365 seconds"
    assert warm <= 335, f"{dialect.name} warm rebuild {warm:.1f}s exceeds 335 seconds"
    reparse = timings["pipelines_re-parse_seconds"]
    assert reparse <= 10, f"{dialect.name} one-pipeline re-parse {reparse:.1f}s exceeds 10 seconds"
