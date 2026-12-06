"""The React interface in a real browser: Home, a pipeline's runs and one run with its recovery."""

import os
import re
from pathlib import Path
from urllib.parse import quote

import pytest
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text

from etl_craft.core.actor import Actor, ActorKind, acting_as
from etl_craft.core.enums import ActionName, RunStatus
from fixtures.actions import act
from fixtures.metadata import (
    add_dependency,
    add_pipeline,
    add_task,
    finish_run,
    start_run,
    task_run,
)

pytestmark = pytest.mark.browser
PASSWORD = "correct horse battery"


@pytest.fixture
def scene(site):
    ctx, url = site
    with acting_as(Actor("owner", ActorKind.USER)), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, "OPS")
        extract = add_task(conn, pipeline, "EXTRACT")
        load = add_task(conn, pipeline, "LOAD")
        audit = add_task(conn, pipeline, "AUDIT")
        add_dependency(conn, pipeline, load, extract)
        good = start_run(conn, pipeline)
        task_run(conn, extract, good)
        task_run(conn, load, good)
        task_run(conn, audit, good)
        finish_run(conn, good)
        bad = start_run(conn, pipeline)
        task_run(conn, extract, bad)
        task_run(conn, load, bad, "FAILED")
        task_run(conn, audit, bad)
        finish_run(conn, bad, "FAILED")
    return ctx, url, good, bad


def wait_for_fonts(page):
    """Allow layout to settle within a bounded window, including with fallback fonts."""
    page.evaluate(
        """() => new Promise(resolve => {
            const timeout = setTimeout(resolve, 1000);
            document.fonts.ready.then(() => {
                clearTimeout(timeout);
                resolve();
            });
        })"""
    )


def launch_chromium(pw, **options):
    """Trust only the browser fixture's certificate at Chromium's network layer."""
    pin = os.environ["ETL_CRAFT_TEST_BROWSER_SPKI"]
    return pw.chromium.launch(args=[f"--ignore-certificate-errors-spki-list={pin}"], **options)


def sign_in(page, url, destination="/ui", name="owner"):
    page.goto(url + "/ui/signin?return_to=" + quote(destination, safe=""))
    page.get_by_label("Account name", exact=True).fill(name)
    page.get_by_label("Password", exact=True).fill(PASSWORD)
    page.get_by_role("button", name="Sign in", exact=True).click()
    page.wait_for_url(url + destination)
    wait_for_fonts(page)


@pytest.mark.parametrize("scheme,width", (("light", 1440), ("dark", 1440), ("light", 390)))
def test_both_refresh_controls_show_the_strict_reason(scene, scheme, width):
    _, url, _, _ = scene
    with sync_playwright() as pw:
        browser, page, _ = open_page(
            pw,
            color_scheme=scheme,
            viewport={"width": width, "height": 1000},
            has_touch=width == 390,
        )
        sign_in(page, url, "/ui/projects/default/pipelines")
        for path, label in (
            ("pipelines", "Re-parse all"),
            ("pipelines/OPS", "Re-parse pipeline"),
        ):
            page.goto(f"{url}/ui/projects/default/{path}")
            if path == "pipelines":
                reparse = page.get_by_role("button", name=label, exact=True)
            else:  # the pipeline's re-parse is an item in the grid's Options menu
                page.get_by_role("button", name="Options", exact=True).click()
                reparse = page.get_by_role("menuitem", name=label, exact=True)
                expect(reparse).to_have_attribute("aria-disabled", "true")
            expect(reparse).to_have_accessible_description(
                re.compile("standalone pipeline re-parse requires RELAXED")
            )
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if path == "pipelines":
                expect(reparse).to_be_disabled()
                assert reparse.evaluate("""button => {
                    const [summary, actions] = button.closest('header').children;
                    const a = summary.getBoundingClientRect(), b = actions.getBoundingClientRect();
                    return a.right <= b.left || a.bottom <= b.top;
                }""")
            expect(page.get_by_role("tooltip")).to_have_count(0)
            if width == 390:
                reparse.tap(force=True)
            else:
                reparse.hover()
            expect(page.get_by_role("tooltip")).to_contain_text(
                "standalone pipeline re-parse requires RELAXED"
            )
            screenshots = os.environ.get("ETL_CRAFT_UI_SCREENSHOTS")
            if screenshots:
                file = Path(screenshots) / f"refresh-{path.replace('/', '-')}-{scheme}-{width}.png"
                file.parent.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=file, full_page=True)
        browser.close()


def test_refresh_selected_is_grayed_out_with_the_reason_on_strict(scene):
    _, url, _, _ = scene
    with sync_playwright() as pw:
        browser, page, _ = open_page(pw, viewport={"width": 1280, "height": 1000})
        sign_in(page, url, "/ui/projects/default/pipelines")
        page.get_by_role("checkbox", name="Select OPS", exact=True).check()
        reparse = page.get_by_role("button", name="Re-parse selected", exact=True)
        expect(reparse).to_be_disabled()
        reparse.hover()
        expect(page.get_by_role("tooltip")).to_contain_text(
            "standalone pipeline re-parse requires RELAXED"
        )
        browser.close()


def pause_item(scope, name, pipeline="OPS"):
    """Open the pipeline's Pause menu in ``scope`` and return its ``name`` item on the page.

    Tries a click, then keyboard activation, and retries: the trigger can re-render after an action.
    """
    page = getattr(scope, "page", scope)  # a Locator has .page; a Page is the page
    trigger = scope.get_by_role("button", name=f"Pause options for {pipeline}", exact=True)
    item = page.get_by_role("menuitem", name=name, exact=True)
    for key in (None, "Enter", "Space", None, "Enter"):
        if key is None:
            trigger.click()
        else:
            trigger.focus()
            page.keyboard.press(key)
        try:
            item.wait_for(state="visible", timeout=3000)
            return item
        except PlaywrightTimeoutError:
            page.keyboard.press("Escape")
    item.wait_for(state="visible", timeout=5000)
    return item


def open_page(pw, *, show_scrollbars=False, **options):
    browser = launch_chromium(
        pw, ignore_default_args=["--hide-scrollbars"] if show_scrollbars else None
    )
    page = browser.new_context(ignore_https_errors=True, **options).new_page()
    page.context.set_default_timeout(10_000)  # a loaded runner needs more than 5 s
    problems = []
    page.on(
        "console",
        lambda m: (
            problems.append(f"{m.text} [{m.location.get('url', '')}]")
            if m.type == "error"
            else None
        ),
    )
    page.on("pageerror", lambda e: problems.append(str(e)))
    return browser, page, problems


def test_home_renders_when_inter_is_unavailable(site):
    _, url = site
    with sync_playwright() as pw:
        browser, page, _ = open_page(pw)
        failed = []
        page.on("requestfailed", lambda request: failed.append(request.url))
        page.route("**/inter-latin-wght-normal-*.woff2", lambda route: route.abort())
        sign_in(page, url)
        expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
        assert any("/inter-latin-wght-normal-" in path for path in failed)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()


def test_home_runs_and_run_detail_lead_to_a_confirmed_recovery(scene):
    ctx, url, _, bad = scene
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw)
        sign_in(page, url)
        expect(page.get_by_role("heading", name="Home", exact=True)).to_be_visible()
        page.get_by_role("navigation", name="Main").get_by_role("link", name="Pipelines").click()
        expect(page.get_by_role("heading", name="Monitor")).to_be_visible()
        failing = page.get_by_role("table", name="Monitor")
        expect(failing.get_by_role("link", name=f"#{bad}", exact=True)).to_be_visible()
        expect(failing.get_by_role("row").filter(has_text=f"#{bad}")).to_contain_text(
            "The latest whole run failed"
        )
        page.get_by_role("link", name="Run history", exact=True).click()
        expect(page.get_by_role("heading", name="Run history")).to_be_visible()
        page.goto(f"{url}/ui/projects/default/pipelines/OPS?run={bad}")
        expect(page.get_by_role("heading", name="OPS", exact=True, level=1)).to_be_visible()
        expect(
            page.get_by_role("table", name="Run grid").locator("[aria-current=true]")
        ).to_have_count(1)
        expect(page.get_by_label("Run identifier", exact=True)).to_have_attribute(
            "title", re.compile(rf"-{bad}$")
        )
        page.get_by_role("button", name="Graph", exact=True).click()
        graph = page.get_by_role("group", name="Task graph")
        expect(graph.get_by_text("EXTRACT")).to_be_visible()
        expect(graph.get_by_text("LOAD")).to_be_visible()
        # The node selects lineage; its menu inspects the task in the existing workspace.
        expect(graph.locator("[data-focus=none]")).to_have_count(3)
        graph.locator('[data-id="LOAD"]').get_by_text("Failed", exact=True).click()
        expect(graph.locator("[data-focus=focus]")).to_have_count(1)
        expect(graph.locator("[data-focus=lineage]")).to_have_count(1)  # EXTRACT, upstream of LOAD
        expect(graph.locator("[data-focus=dim]")).to_have_count(1)  # AUDIT is unrelated
        expect(page.get_by_role("region", name="Task LOAD", exact=True)).to_have_count(0)
        graph.get_by_role("button", name="Node actions for LOAD").click()
        page.get_by_role("menuitem", name="Inspect task", exact=True).click()
        expect(page.get_by_role("region", name="Task LOAD", exact=True)).to_be_visible()
        # Run actions live on the run: go up one level in the selection path.
        page.get_by_role("navigation", name="Selection").get_by_role(
            "button", name=re.compile(r"^Run #")
        ).click()
        page.get_by_role("button", name="Recover run").click()
        dialog = page.get_by_role("dialog")
        expect(dialog.get_by_text("default")).to_be_visible()
        submit = dialog.get_by_role("button", name="Recover run")
        expect(submit).to_be_disabled()
        dialog.get_by_label("Reason (kept in the audit trail)").fill("fixed the source")
        submit.click()
        expect(page.get_by_role("status").filter(has_text="Recover accepted")).to_be_visible()
        assert problems == []
        browser.close()
    with ctx.engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT ACTION AS action, REASON AS reason FROM AUD_CONTROL_REQUESTS "
                "WHERE PIPELINE_RUN_ID=:run"
            ),
            {"run": bad},
        ).all()
    assert [(row.action, row.reason) for row in rows] == [("RECOVER", "fixed the source")]


def test_the_runs_table_filters_by_status_and_pipeline_in_the_address(scene):
    _, url, good, bad = scene
    with sync_playwright() as pw:
        browser, page, _ = open_page(pw)
        sign_in(page, url, "/ui/projects/default/runs")
        table = page.get_by_role("table", name="Pipeline runs")
        expect(table.get_by_role("link", name=f"#{good}")).to_be_visible()
        expect(table.get_by_role("link", name=f"#{bad}")).to_be_visible()
        page.get_by_role("combobox", name="Status").select_option("FAILED")
        expect(table.get_by_role("link", name=f"#{good}")).to_have_count(0)
        expect(table.get_by_role("link", name=f"#{bad}")).to_be_visible()
        assert "status=FAILED" in page.url
        page.reload()
        expect(page.get_by_role("combobox", name="Status")).to_have_value("FAILED")
        browser.close()


def test_a_viewer_sees_the_failed_run_but_no_recover_action(scene):
    ctx, url, _, bad = scene
    act(
        ctx,
        ActionName.ACCESS_GRANT,
        project="default",
        account="alice",
        role="CAN_VIEW",
        reason="view the runs",
    )
    with sync_playwright() as pw:
        browser, page, _ = open_page(pw)
        sign_in(page, url, f"/ui/projects/default/pipelines/OPS?run={bad}", name="alice")
        expect(page.get_by_label("Run identifier", exact=True)).to_have_attribute(
            "title", re.compile(rf"-{bad}$")
        )
        expect(page.get_by_text("Failed", exact=True).first).to_be_visible()
        recover = page.get_by_role("button", name="Recover run")
        expect(recover).to_be_visible()
        expect(recover).to_be_disabled()  # grayed out, with the server's reason
        browser.close()


def test_production_is_unmistakable_and_recovery_needs_the_project_code(scene):
    ctx, url, _, bad = scene
    act(
        ctx,
        ActionName.PROJECT_SET,
        project="default",
        environment_type="PROD",
        governance="STRICT",
        reason="production project",
    )
    with sync_playwright() as pw:
        browser, page, _ = open_page(pw)
        sign_in(page, url, f"/ui/projects/default/pipelines/OPS?run={bad}")
        expect(page).to_have_title(f"PRODUCTION · default · OPS #{bad} · etl-craft")
        strip = page.get_by_role("status").filter(has_text="PRODUCTION")
        expect(strip).to_be_visible()
        expect(strip).not_to_contain_text("default")  # the project is named once, in the switcher
        expect(page.get_by_role("button", name="Switch project")).to_have_text("default")
        page.get_by_role("button", name="Recover run").click()
        dialog = page.get_by_role("dialog")
        dialog.get_by_label("Reason (kept in the audit trail)").fill("urgent")
        submit = dialog.get_by_role("button", name="Recover run")
        expect(submit).to_be_disabled()
        dialog.get_by_label("This is PRODUCTION").fill("default")
        expect(submit).to_be_enabled()
        browser.close()


def test_the_navigation_collapses_to_icons_keeps_its_links_and_is_remembered(scene):
    _, url, _, _ = scene
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1280, "height": 900})
        sign_in(page, url, "/ui/projects/default/runs")
        nav = page.get_by_role("navigation", name="Main")
        runs = nav.get_by_role("link", name="Pipelines", exact=True)
        wide = runs.bounding_box()["width"]
        expect(nav.get_by_text("Pipelines", exact=True)).to_be_visible()
        # the column runs down to the footer bar, however short the page, and the footer to the edge
        side, footer = page.locator("aside").bounding_box(), page.locator("footer").bounding_box()
        assert abs(side["y"] + side["height"] - footer["y"]) <= 1
        assert footer["y"] + footer["height"] >= 899
        page.get_by_role("button", name="Collapse the navigation").click()
        expect(runs).to_have_accessible_name("Pipelines")
        expect(page.locator("aside")).to_have_css("width", "56px")
        assert runs.bounding_box()["width"] < wide / 2
        expect(runs).to_have_attribute("title", "Pipelines")
        assert runs.locator("svg").count() == 1
        page.reload()
        expect(page.get_by_role("button", name="Expand the navigation")).to_be_visible()
        page.get_by_role("button", name="Expand the navigation").click()
        expect(nav.get_by_text("Pipelines", exact=True)).to_be_visible()
        assert runs.locator("svg").count() == 1
        assert problems == []
        browser.close()


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1280, 390])
def test_every_page_renders_cleanly_in_both_themes_and_on_a_phone(scene, scheme, width):
    _, url, _, bad = scene
    shots = os.environ.get("ETL_CRAFT_UI_SCREENSHOTS")
    pages = {
        "home": "/ui",
        "runs": "/ui/projects/default/runs",
        "run": f"/ui/projects/default/runs/OPS/{bad}",
    }
    with sync_playwright() as pw:
        browser, page, problems = open_page(
            pw, color_scheme=scheme, viewport={"width": width, "height": 900}
        )
        sign_in(page, url)
        for name, path in pages.items():
            page.goto(url + path)
            page.wait_for_load_state("networkidle")
            expect(page.locator("main")).to_be_visible()
            overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
            assert overflow <= 0, f"{name} scrolls sideways by {overflow}px at {width}px"
            assert page.evaluate("document.documentElement.dataset.theme") == scheme
            if shots:
                Path(shots).mkdir(parents=True, exist_ok=True)
                page.screenshot(path=f"{shots}/{name}-{scheme}-{width}.png", full_page=True)
        assert problems == [], "console errors (a refused style or script shows here)"
        browser.close()


def test_a_run_offers_its_logs_and_a_running_run_offers_reconcile(scene):
    ctx, url, good, _ = scene
    with acting_as(Actor("owner", ActorKind.USER)), ctx.engine.begin() as conn:
        pipeline = conn.execute(
            text("SELECT PIPELINE_ID AS id FROM CFG_PIPELINES WHERE PIPELINE_CODE='OPS'")
        ).scalar_one()
        running = start_run(conn, pipeline)
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1280, "height": 900})
        sign_in(page, url, f"/ui/projects/default/pipelines/OPS?run={good}")
        actions = page.get_by_role("button", name="Run actions, logs and key")
        actions.click()  # the logs are in the run's one actions menu
        link = page.get_by_role("menuitem", name="Download run log")
        expect(link).to_have_attribute(
            "href", f"/api/v1/projects/default/run-log?pipeline_code=OPS&run_id={good}"
        )
        expect(page.get_by_role("menuitem", name="Download logs (zip)")).to_be_visible()
        reconcile = page.get_by_role("menuitem").filter(has_text="Reconcile")
        # Reconcile is pipeline-scoped: the server accepts it on an ended run (a no-op when no owner
        # has expired), so the answer is available and the item is not grayed out.
        expect(reconcile).to_be_visible()
        expect(reconcile).not_to_have_attribute("aria-disabled", "true")
        page.keyboard.press("Escape")
        page.goto(url + f"/ui/projects/default/pipelines/OPS?run={running}")
        page.get_by_role("button", name="Run actions, logs and key").click()
        page.get_by_role("menuitem").filter(has_text="Reconcile").click()
        dialog = page.get_by_role("dialog")
        expect(dialog.get_by_text("fences attempts", exact=False)).to_be_visible()
        dialog.get_by_role("button", name="Cancel").click()
        page.goto(url + "/ui/projects/default/pipelines")
        expect(page.get_by_role("button", name="Re-parse all")).to_be_visible()  # owner is admin
        assert problems == []
        browser.close()


def test_shortcuts_copy_run_key_and_live_status_are_offered(scene):
    _, url, good, _ = scene
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1280, "height": 900})
        page.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=url)
        sign_in(page, url, f"/ui/projects/default/pipelines/OPS?run={good}")
        expect(page.get_by_role("status").filter(has_text="Live")).to_be_visible()
        page.get_by_role("button", name="Run actions, logs and key").click()
        page.get_by_role("menuitem", name="Copy run key").click()
        expect(page.get_by_role("status").filter(has_text="Run key copied.")).to_be_visible()
        page.keyboard.press("?")
        dialog = page.get_by_role("dialog")
        expect(dialog.get_by_text("Keyboard shortcuts")).to_be_visible()
        dialog.get_by_role("button", name="Close shortcuts").click()
        expect(dialog).to_have_count(0)
        page.get_by_role("button", name="Account menu").click()
        page.get_by_role("menuitem", name="Keyboard shortcuts").click()
        expect(page.get_by_role("dialog").get_by_text("opens this list")).to_be_visible()
        assert problems == []
        browser.close()


def shoot(page, name):
    shots = os.environ.get("ETL_CRAFT_UI_SCREENSHOTS")
    if shots:
        Path(shots).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=f"{shots}/{name}.png")


def test_the_project_runs_list_and_a_pipeline_share_one_layout(scene):
    _, url, good, _bad = scene
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1280, "height": 800})
        sign_in(page, url, "/ui/projects/default/runs")
        expect(page.get_by_text("Run durations")).to_have_count(
            0
        )  # under five runs the table says it all
        expect(page.get_by_role("columnheader", name="Identifier")).to_have_count(0)
        expect(page.get_by_role("link", name=f"#{good}", exact=True)).to_have_attribute(
            "title", re.compile(r"^OPS-")
        )  # the string identifier is the run number's tooltip
        shoot(page, "runs-list")
        page.get_by_role("link", name=f"#{good}", exact=True).click()
        expect(page.get_by_role("heading", name=f"Run #{good}", exact=True)).to_be_visible()
        expect(page).to_have_url(f"{url}/ui/projects/default/runs/OPS/{good}")
        assert problems == []
        browser.close()


def test_task_instances_open_the_task_panel_and_restore_the_run(scene):
    _, url, _, bad = scene
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1280, "height": 900})
        sign_in(page, url, f"/ui/projects/default/pipelines/OPS?run={bad}")
        table = page.get_by_role("table", name="Task instances")
        # A task chosen from the instances opens its task run at once: no panel within the panel.
        table.get_by_role("button", name="LOAD", exact=True).click()
        expect(page.get_by_role("complementary", name="Task LOAD summary")).to_have_count(0)
        details = page.get_by_role("region", name="Task LOAD", exact=True)
        expect(details.get_by_role("tab", name="Logs")).to_have_attribute("aria-selected", "true")
        shoot(page, "run-page")
        page.get_by_role("navigation", name="Selection").get_by_role(
            "button", name=f"Run #{bad}", exact=True
        ).click()
        expect(table).to_be_visible()
        assert problems == []
        browser.close()


def test_an_active_run_graph_refreshes_task_states_without_the_run_tab(site):
    ctx, url = site
    with acting_as(Actor("owner", ActorKind.USER)), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, "LIVE")
        copy = add_task(conn, pipeline, "COPY")
        after = add_task(conn, pipeline, "AFTER")
        done = add_task(conn, pipeline, "DONE")
        run = start_run(conn, pipeline)
        task_run(conn, copy, run, RunStatus.IN_PROGRESS)
        task_run(conn, done, run, RunStatus.SUCCESS)
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1280, "height": 900})
        sign_in(page, url, f"/ui/projects/default/pipelines/LIVE?run={run}")
        graph_view = page.get_by_role("button", name="Graph", exact=True)
        graph_view.click()
        # Selection buttons build the next address from the rendered one: wait for the view to
        # render before the next click, or the click restores the grid.
        expect(graph_view).to_have_attribute("aria-pressed", "true")
        page.get_by_role("navigation", name="Selection").get_by_role(
            "button", name="LIVE", exact=True
        ).click()
        expect(graph_view).to_have_attribute("aria-pressed", "true")
        expect(page.get_by_role("tab", name="Overview", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        page.wait_for_load_state("networkidle")
        graph = page.get_by_role("group", name="Task graph")
        copy_node = graph.locator('.react-flow__node[data-id="COPY"]')
        after_node = graph.locator('.react-flow__node[data-id="AFTER"]')
        done_node = graph.locator('.react-flow__node[data-id="DONE"]')
        # The first states arrive with the graph's state request, which refreshes every 5 s.
        expect(copy_node.get_by_text("Running", exact=True)).to_be_visible(timeout=12_000)
        expect(after_node.get_by_text("Queued", exact=True)).to_be_visible(timeout=12_000)
        with acting_as(Actor("owner", ActorKind.USER)), ctx.engine.begin() as conn:
            task_run(conn, copy, run, RunStatus.SKIPPED)
            task_run(conn, after, run, RunStatus.IN_PROGRESS)
        expect(copy_node.get_by_text("Skipped", exact=True)).to_be_visible(timeout=12_000)
        expect(copy_node.locator(".diagram-node")).to_have_class(re.compile("border-l-idle-solid"))
        expect(after_node.get_by_text("Running", exact=True)).to_be_visible()
        expect(after_node.locator(".diagram-node")).to_have_class(re.compile("border-l-run-solid"))
        expect(done_node.locator(".diagram-node")).to_have_class(re.compile("border-l-ok-solid"))
        for node, tone in ((copy_node, "idle"), (after_node, "run"), (done_node, "ok")):
            page.wait_for_function(
                """([element, tone]) => {
                const sample = document.createElement('span');
                sample.style.borderLeftColor = `var(--${tone}-solid)`;
                element.append(sample);
                const expected = getComputedStyle(sample).borderLeftColor;
                sample.remove();
                return getComputedStyle(element).borderLeftColor === expected;
            }""",
                arg=[node.locator(".diagram-node").element_handle(), tone],
                timeout=5000,
            )
        assert (
            page.request.get(url + f"/api/v1/projects/default/runs/{run}").json()["status"]
            == RunStatus.IN_PROGRESS
        )
        shots = os.environ.get("ETL_CRAFT_UI_SCREENSHOTS")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
            for scheme in ["light", "dark"]:
                page.evaluate("theme => document.documentElement.dataset.theme = theme", scheme)
                for width in [1280, 390]:
                    page.set_viewport_size({"width": width, "height": 900})
                    page.screenshot(path=f"{shots}/active-graph-{scheme}-{width}.png")
        assert problems == []
        browser.close()


def test_run_addresses_validate_the_complete_stored_label(scene):
    from urllib.parse import quote

    ctx, url, _, bad = scene
    label = act(ctx, ActionName.RUN_DETAIL, run_id=bad).run_label
    with sync_playwright() as pw:
        browser, page, _ = open_page(pw)
        sign_in(page, url, "/ui/projects/default/pipelines/OPS")
        page.goto(
            url + "/ui/projects/default/pipelines/OPS?run=" + quote(label, safe=""),
            wait_until="domcontentloaded",
        )
        expect(page.get_by_label("Run identifier", exact=True)).to_have_attribute("title", label)
        for value in (label.lower(), "WRONG-" + label):
            page.goto(url + "/ui/projects/default/pipelines/OPS?run=" + quote(value, safe=""))
            expect(page.get_by_role("alert")).to_contain_text("stored label differs")
            expect(page.get_by_role("alert")).to_contain_text(label)
            expect(page.get_by_role("button", name="Recover run", exact=True)).to_have_count(0)
        shots = os.environ.get("ETL_CRAFT_UI_SCREENSHOTS")
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
            for theme in ("light", "dark"):
                page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
                for width in (1280, 390):
                    page.set_viewport_size({"width": width, "height": 900})
                    page.screenshot(path=f"{shots}/run-label-refusal-{theme}-{width}.png")
        browser.close()


def test_phone_run_cards_keep_labels_on_one_line_and_every_field_in_view(site):
    ctx, url = site
    code = "SUPPORT_INSIGHTS_ALPHA_INTERACTION_INGESTION_HISTORY"
    with acting_as(Actor("owner", ActorKind.USER)), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, code)
        conn.execute(
            text("UPDATE CFG_PIPELINES SET PIPELINE_PARAMETERS=:params WHERE PIPELINE_ID=:id"),
            {"params": '{"TAGS":["team:support"]}', "id": pipeline},
        )
        run = start_run(conn, pipeline)
        finish_run(conn, run)
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 390, "height": 1000})
        sign_in(page, url, "/ui/projects/default/runs")
        table = page.get_by_role("table", name="Pipeline runs")
        link = table.get_by_role("link", name=f"#{run}", exact=True)
        expect(link).to_be_visible()
        row = table.get_by_role("row").filter(
            has=page.get_by_role("link", name=f"#{run}", exact=True)
        )
        label = row.locator("[data-run-label]")
        full = label.inner_text()
        assert full.startswith(code)
        expect(label).to_have_attribute("title", full)
        expect(label).to_have_css("white-space", "nowrap")
        # Layout is measured once it settles; evaluate alone reads a single frame.
        page.wait_for_function(
            """code => [...document.querySelectorAll("[data-run-label]")].some(el =>
                el.title.startsWith(code) && el.getBoundingClientRect().height <=
                parseFloat(getComputedStyle(el).lineHeight) + 1)""",
            arg=code,
        )
        expect(label).to_have_css("text-overflow", "ellipsis")
        assert label.evaluate("el => el.scrollWidth > el.clientWidth")
        link.focus()
        expect(page.get_by_role("tooltip")).to_have_text(full)
        for field in (
            "Status",
            "Pipeline",
            "Trigger",
            "Logical date",
            "Started",
            "Duration",
            "Started by",
        ):
            cell = row.locator(f'[data-label="{field}"]')
            expect(cell).to_be_visible()
            box = cell.bounding_box()
            assert box["x"] >= 16 and box["x"] + box["width"] <= 374
        controls = [
            page.get_by_role("combobox", name=title, exact=True) for title in ("Pipeline", "Status")
        ]
        controls.append(page.get_by_role("button", name="Tags", exact=True))
        boxes = [control.bounding_box() for control in controls]
        assert boxes[0]["y"] < boxes[1]["y"] < boxes[2]["y"]
        assert len({round(box["height"]) for box in boxes}) == 1
        assert page.evaluate("document.documentElement.scrollWidth - innerWidth") == 0
        assert problems == []
        browser.close()


def test_shared_phone_frame_and_table_resize_controls_have_accessible_names(scene):
    _, url, _, _ = scene
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 390, "height": 900})
        sign_in(page, url, "/ui/projects/default/runs")
        expect(
            page.get_by_role("banner").get_by_role("link", name="etl-craft", exact=True)
        ).to_be_visible()
        expect(
            page.get_by_role("button", name="Switch project: default", exact=True)
        ).to_be_visible()
        expect(page.get_by_role("button", name="Account menu: owner", exact=True)).to_be_visible()
        page.set_viewport_size({"width": 1440, "height": 900})
        resize = page.get_by_role("separator", name="Resize the Run column", exact=True)
        expect(resize).to_have_attribute("aria-valuenow", re.compile(r"\d+"))
        expect(resize).to_have_attribute("aria-valuemin", "64")
        expect(resize).to_have_attribute("aria-valuemax", "900")
        assert resize.bounding_box()["width"] >= 20
        assert problems == []
        browser.close()
