"""Real stored runs and logs in the run and pipeline task panels across themes."""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from test_react_ui import open_page, shoot, sign_in

from etl_craft.config.targets import active_catalog
from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.counts import Counts
from etl_craft.core.enums import FailureClass
from etl_craft.core.error_anchors import ErrorAnchors, ErrorEvent
from etl_craft.core.failures import Failure
from etl_craft.engine import transitions
from etl_craft.engine.attempt_resources import AttemptResources, record_resources
from etl_craft.execution.attempt_records import attempt_log_path
from etl_craft.services.retention import retaining
from etl_craft.warehouse.connection import open_warehouse
from fixtures.metadata import add_pipeline, add_task, finish_run, start_run

pytestmark = pytest.mark.browser


@pytest.fixture
def triage(site):
    ctx, url = site
    with acting_as(SYSTEM_ACTOR), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, "TRIAGE")
        tasks = {
            name: add_task(conn, pipeline, name, "PYTHON" if name == "PYTHON_JOB" else "SQL")
            for name in ("PYTHON_JOB", "COMPACT", "LIVE", "RETRY", "EXPIRED")
        }
        tasks["LOAD"] = add_task(conn, pipeline, "LOAD", TARGET_OBJECT="main.sales")
        for _ in range(2):
            historical = start_run(conn, pipeline)
            _attempt(conn, ctx, historical, tasks["COMPACT"], "COMPACT", 1, "SUCCESS", 2)
            finish_run(conn, historical)
        run = start_run(conn, pipeline)
        rss = []
        load = _attempt(conn, ctx, run, tasks["LOAD"], "LOAD", 1, "FAILED", 8)
        rss.append(load)
        task_run = conn.execute(
            text("SELECT TASK_RUN_ID FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:attempt"),
            {"attempt": load},
        ).scalar_one()
        rss.append(_attempt(conn, ctx, run, tasks["COMPACT"], "COMPACT", 1, "SUCCESS", 20))
        _attempt(conn, ctx, run, tasks["PYTHON_JOB"], "PYTHON_JOB", 1, "SUCCESS", 2)
        _attempt(conn, ctx, run, tasks["LIVE"], "LIVE", 1, "RUNNING", 2)
        _attempt(conn, ctx, run, tasks["RETRY"], "RETRY", 1, "FAILED", 2)
        _attempt(conn, ctx, run, tasks["RETRY"], "RETRY", 2, "SUCCESS", 3)
        expired = _attempt(conn, ctx, run, tasks["EXPIRED"], "EXPIRED", 1, "FAILED", 1)
        with retaining():
            conn.execute(
                text("UPDATE AUD_TASK_ATTEMPTS SET LOG_REMOVED_AT=:date WHERE ATTEMPT_ID=:id"),
                {"date": datetime.now(UTC), "id": expired},
            )
    with acting_as(SYSTEM_ACTOR):
        for attempt in rss:
            record_resources(ctx.engine, attempt, "browser", AttemptResources(220 * 1024**2, 4))
    table = f"{active_catalog(ctx.config)}.main.sales__rejects"
    with open_warehouse(ctx.config) as warehouse, warehouse.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE {table} (EC_PIPELINE_ID BIGINT, EC_PIPELINE_RUN_ID BIGINT, "
                "EC_TASK_RUN_ID BIGINT, EC_REJECT_REASON VARCHAR)"
            )
        )
        conn.execute(
            text(f"INSERT INTO {table} VALUES (:pipeline,:run,:task,:reason)"),
            [
                {"pipeline": pipeline, "run": run, "task": task_run, "reason": reason}
                for reason in ["invalid integer"] * 8 + ["overflow"] * 2
            ],
        )
    return url, run


def _attempt(conn, ctx, run, task, code, number, status, duration, *, counts: Counts | None = None):
    task_run = transitions.find_or_create_task_run(conn, task, run).task_run_id
    path = attempt_log_path(ctx.config, "TRIAGE", run, code, number, project_id=1)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    context = f"[pipeline=TRIAGE task={code} attempt={number}]"
    log = (
        f"2026-11-28 00:00:00,000 INFO etl_craft.handlers.sql.session {context}: "
        "read source: 1200 row(s) (0.12s)\n"
    )
    if status == "FAILED":
        log += (
            f"2026-11-28 00:00:01,000 ERROR etl_craft.handlers.sql.session {context}: "
            "[event 1] duplicate key value\n"
            f"2026-11-28 00:00:01,000 ERROR etl_craft.handlers.task_log {context}: "
            "[event 2] merge aborted\n"
            "Traceback (most recent call last):\n"
            '  File "merge.py", line 12, in merge\n'
            "IntegrityError: duplicate key value violates unique constraint\n"
        )
    path.write_text(log)
    attempt = transitions.queue_attempt(conn, task_run, SYSTEM_ACTOR)
    now = datetime.now(UTC)
    transitions.claim_attempt(
        conn, attempt, SYSTEM_ACTOR, owner="browser", lease_expires_at=now + timedelta(seconds=120)
    )
    transitions.start_attempt(conn, attempt, SYSTEM_ACTOR, owner="browser")
    started = now - timedelta(seconds=duration)
    conn.execute(
        text(
            "UPDATE AUD_TASK_ATTEMPTS SET STARTED_AT=:started, QUEUED_AT=:queued, LOG_PATH=:log "
            "WHERE ATTEMPT_ID=:attempt"
        ),
        {
            "started": started,
            "queued": started - timedelta(seconds=2),
            "log": str(path),
            "attempt": attempt,
        },
    )
    if status == "RUNNING":
        return attempt
    if status == "FAILED":
        first = ErrorEvent(1, "Merge", "IntegrityError", "SQL_GUARD", FailureClass.PERMANENT)
        last = ErrorEvent(2, "Merge", "SqlGuardError", "SQL_GUARD", FailureClass.PERMANENT)
        failure = Failure(FailureClass.PERMANENT, "IntegrityError", "23505")
        transitions.record_attempt_failure(
            conn, attempt, failure, anchors=ErrorAnchors(first, last)
        )
    if counts is None:
        counts = (
            Counts()
            if code == "PYTHON_JOB"
            else Counts(
                source_count=1200,
                rows_written=0 if status == "FAILED" else 1190,
                reject_count=10 if code == "LOAD" else 0,
            )
        )
    transitions.finish_attempt(conn, attempt, status, SYSTEM_ACTOR, owner="browser", counts=counts)
    return attempt


@pytest.mark.parametrize("site", ["statistics"], indirect=True)
@pytest.mark.parametrize(
    "scheme,width", [("light", 1440), ("dark", 1440), ("light", 390), ("dark", 390)]
)
def test_task_triage_and_run_statistics(triage, scheme, width):
    url, run = triage
    route = f"/ui/projects/default/runs/TRIAGE/{run}"
    with sync_playwright() as pw:
        browser, page, _ = open_page(
            pw,
            color_scheme=scheme,
            viewport={"width": width, "height": 950},
            has_touch=width == 390,
        )
        requests = []
        page.on(
            "request",
            lambda request: requests.append(request.url) if "/api/v1/" in request.url else None,
        )
        sign_in(page, url, route + "?view=statistics")
        table = page.get_by_role("table", name="Run statistics")
        expect(table.get_by_role("button", name="LOAD", exact=True)).to_be_visible()
        if width == 390:
            expect(table.locator("thead")).to_be_hidden()
            assert (
                table.locator("tbody tr").first.evaluate("(row) => getComputedStyle(row).display")
                != "table-row"
            )
        else:
            expect(table.get_by_role("columnheader", name="Duration")).to_be_visible()
        expect(table.get_by_role("button", name="Reject breakdown for LOAD")).to_be_visible()
        assert sum(path.endswith(f"/runs/{run}/statistics") for path in requests) == 1
        assert not any("/status?" in path or "/steps?" in path for path in requests)
        table.get_by_role("button", name="Earlier tries", exact=True).click()
        expect(table.get_by_role("button", name="Try 1", exact=True)).to_be_visible()
        shoot(page, f"statistics-{scheme}-{width}")
        if width == 390:
            table.get_by_role("button", name="Try 1", exact=True).evaluate(
                "(button) => button.closest('tr').scrollIntoView({block: 'center'})"
            )
            shoot(page, f"statistics-earlier-tries-{scheme}-{width}")
        table.get_by_role("button", name="Reject breakdown for LOAD").click()
        reject = page.get_by_role("dialog", name="Reject breakdown · LOAD")
        expect(reject.get_by_role("row").filter(has_text="invalid integer")).to_contain_text("8")
        expect(reject.get_by_role("row").filter(has_text="overflow")).to_contain_text("2")
        shoot(page, f"statistics-rejects-{scheme}-{width}")
        reject.get_by_role("button", name="Close").click()
        for task in ("LOAD", "PYTHON_JOB", "LIVE", "COMPACT", "RETRY", "EXPIRED"):
            page.goto(url + route + f"?view=list&task={task}")
            panel = page.get_by_role("region", name=f"Task {task}", exact=True)
            expect(panel.get_by_role("tab", name="Logs")).to_have_attribute("aria-selected", "true")
            expect(panel.get_by_role("link", name="Open in catalog")).to_have_attribute(
                "href", f"/ui/projects/default/catalog/tasks/TRIAGE.{task}?tab=mapping"
            )
            metrics = panel.get_by_role("region", name="Metrics")
            expect(metrics).to_be_visible()
            # The metrics strip wraps instead of scrolling; the page never scrolls sideways.
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            failure = panel.get_by_role("region", name="Failure summary")
            # A failed try's failure is a tab of its own, present only when the try failed.
            failure_tab = panel.get_by_role("tab", name=re.compile(r"Try \d+ failure"))
            if task in {"LOAD", "EXPIRED"}:
                failure_tab.click()
                expect(failure.get_by_role("row").filter(has_text="Native code")).to_contain_text(
                    "23505"
                )
                if task == "EXPIRED":
                    expect(failure.get_by_text("log expired", exact=False).first).to_be_visible()
                else:
                    link = failure.get_by_role("button", name="Go to line 3 for last error")
                    expect(link).to_be_visible()
                panel.get_by_role("tab", name="Logs").click()
            else:
                expect(failure_tab).to_have_count(0)
            if task == "PYTHON_JOB":
                expect(panel.get_by_text("Read", exact=True)).to_have_count(0)
            if task == "COMPACT":
                expect(metrics.get_by_text("Median")).to_have_count(0)
            if task == "RETRY":
                expect(panel.get_by_text("Try 2", exact=True)).to_be_visible()
            expect(page.get_by_role("table", name="Run tasks")).to_be_visible()
            if task == "EXPIRED":
                expired = panel.locator("p").filter(has_text="Attempt 1 log expired on")
                expect(expired).to_be_visible()
            else:
                expect(panel.get_by_role("region", name="Attempt log")).to_be_visible()
            if width == 390:
                panel.evaluate("(node) => node.scrollIntoView({block: 'start'})")
            shoot(page, f"task-{task.lower()}-{scheme}-{width}")
            if task in {"LOAD", "EXPIRED"}:
                metrics.evaluate("(table) => table.scrollIntoView({block: 'start'})")
                shoot(page, f"task-{task.lower()}-metrics-{scheme}-{width}")
            if task == "LOAD":
                metrics.get_by_role("button", name="Reject breakdown for 10 rows").click()
                expect(page.get_by_role("table", name="Rejected rows by reason")).to_be_visible()
                page.get_by_role("dialog").get_by_role("button", name="Close").click()
                failure_tab.click()
                link.click()
                expect(panel.get_by_role("region", name="Attempt log")).to_be_focused()
                expect(
                    panel.get_by_role("region", name="Attempt log").get_by_text(
                        "merge aborted", exact=False
                    )
                ).to_be_visible()
        page.goto(url + f"/ui/projects/default/pipelines/TRIAGE?run={run}&task=LOAD")
        pipeline_task = page.get_by_role("region", name="Task LOAD", exact=True)
        expect(
            pipeline_task.get_by_role("tab", name=re.compile(r"Try \d+ failure"))
        ).to_be_visible()
        expect(pipeline_task.get_by_role("tab", name="Logs")).to_have_attribute(
            "aria-selected", "true"
        )
        browser.close()


@pytest.mark.parametrize("site", ["statistics"], indirect=True)
@pytest.mark.parametrize(
    "scheme,width", [("light", 1440), ("dark", 1440), ("light", 390), ("dark", 390)]
)
def test_a_failed_run_hands_off_its_exact_identity_and_views(triage, scheme, width):
    url, run = triage
    route = f"/ui/projects/default/runs/TRIAGE/{run}"
    with sync_playwright() as pw:
        browser, page, _ = open_page(
            pw,
            color_scheme=scheme,
            viewport={"width": width, "height": 950},
            has_touch=width == 390,
        )
        requests = []
        page.on(
            "request",
            lambda request: requests.append(request.url) if "/api/v1/" in request.url else None,
        )
        sign_in(page, url, route + "?view=list")
        summary = page.get_by_text("Incident handoff", exact=True)
        expect(summary).to_be_visible()
        assert not any("/pipelines/TRIAGE" in path for path in requests)
        summary.focus()
        page.keyboard.press("Enter")
        handoff = page.get_by_label("Handoff text")
        expect(handoff).to_contain_text(f"TRIAGE run #{run}")
        expect(handoff).to_contain_text("Failed: LOAD try 1 (attempt", use_inner_text=True)
        expect(handoff).to_contain_text("PERMANENT, SqlGuardError, 23505")
        expect(handoff).to_contain_text(f"Open: {url}{route}")
        assert sum("/pipelines/TRIAGE" in path for path in requests) == 1
        views = page.get_by_role("navigation", name="Incident views")
        expect(views.get_by_role("link", name="Audit log")).to_have_attribute(
            "href", "/ui/projects/default/pipelines/TRIAGE?tab=audit"
        )
        if width == 390:
            assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
        handoff.evaluate("(node) => node.scrollIntoView({block: 'center'})")
        shoot(page, f"handoff-{scheme}-{width}")
        views.get_by_role("link", name="Audit log").click()
        expect(page.get_by_role("tab", name="Audit log")).to_have_attribute("aria-selected", "true")
        browser.close()


@pytest.mark.parametrize("site", ["statistics"], indirect=True)
@pytest.mark.parametrize("scheme,width", [("light", 1440), ("dark", 1440), ("light", 390)])
def test_load_rule_counts_and_python_reject_breakdown_in_task_panel(site, scheme, width):
    """C.1 + C.3: per-attempt load rule counts (with TRIM/SET_NULL) + Python reject breakdown."""
    import os

    from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
    from etl_craft.core.load_rules import LoadRuleCount
    from etl_craft.engine.repository.load_rules import AttemptScope, record_load_rule_counts

    ctx, url = site
    with acting_as(SYSTEM_ACTOR), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, "LAND_UI")
        task_id = add_task(conn, pipeline, "LAND_PY", "PYTHON", TARGET_OBJECT="main.land_orders")
        run = start_run(conn, pipeline)
        attempt = _attempt(
            conn,
            ctx,
            run,
            task_id,
            "LAND_PY",
            1,
            "SUCCESS",
            4,
            counts=Counts(source_count=1300, insert_count=66, rows_written=66, reject_count=1234),
        )
        task_run = conn.execute(
            text("SELECT TASK_RUN_ID FROM AUD_TASK_ATTEMPTS WHERE ATTEMPT_ID=:a"),
            {"a": attempt},
        ).scalar_one()
        record_load_rule_counts(
            conn,
            AttemptScope(1, run, task_run, attempt),
            (
                LoadRuleCount("order_date", LoadProblem.BAD_DATE, LoadAction.REJECT, 1234),
                LoadRuleCount("city", LoadProblem.TEXT_TOO_LONG, LoadAction.TRIM, 42),
                LoadRuleCount("amount", LoadProblem.BAD_NUMBER, LoadAction.SET_NULL, 9),
            ),
        )
        finish_run(conn, run)
    table = f"{active_catalog(ctx.config)}.main.land_orders__rejects"
    with open_warehouse(ctx.config) as warehouse, warehouse.begin() as conn:
        conn.execute(
            text(
                f"CREATE TABLE {table} (EC_PIPELINE_ID BIGINT, EC_PIPELINE_RUN_ID BIGINT, "
                "EC_TASK_RUN_ID BIGINT, EC_REJECT_REASON VARCHAR)"
            )
        )
        conn.execute(
            text(f"INSERT INTO {table} VALUES (:p,:r,:t,:reason)"),
            {"p": pipeline, "r": run, "t": task_run, "reason": "BAD_DATE: invalid calendar date"},
        )
    route = f"/ui/projects/default/runs/LAND_UI/{run}?view=list&task=LAND_PY"
    with sync_playwright() as pw:
        browser, page, _ = open_page(
            pw,
            color_scheme=scheme,
            viewport={"width": width, "height": 950},
            has_touch=width == 390,
        )
        sign_in(page, url, route)
        panel = page.get_by_role("region", name="Task LAND_PY", exact=True)
        lr_table = panel.get_by_role("table", name="Load rule counts")
        expect(lr_table).to_be_visible()
        expect(lr_table).to_contain_text("BAD_DATE")
        expect(lr_table).to_contain_text("1,234")
        expect(lr_table).to_contain_text("TRIM")
        expect(lr_table).to_contain_text("42")
        expect(lr_table).to_contain_text("SET_NULL")
        expect(lr_table).to_contain_text("9")
        if width == 390:
            assert page.evaluate("() => document.documentElement.scrollWidth <= window.innerWidth")
        if shot_dir := os.environ.get("ETL_CRAFT_UI_SCREENSHOTS"):
            Path(shot_dir).mkdir(parents=True, exist_ok=True)
            page.screenshot(
                path=str(Path(shot_dir) / f"load-rules-{scheme}-{width}.png"), full_page=True
            )
        panel.get_by_role("button", name="Reject breakdown for 1,234 rows").click()
        expect(page.get_by_role("table", name="Rejected rows by reason")).to_be_visible()
        expect(page.get_by_role("dialog")).to_contain_text("BAD_DATE: invalid calendar date")
        browser.close()
