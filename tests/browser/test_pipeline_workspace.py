"""The dense execution workspace, including exact task and attempt links."""

import re
from datetime import UTC, datetime, timedelta

import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from test_react_pipelines import shoot
from test_react_ui import open_page, sign_in

from etl_craft.core.actor import Actor, ActorKind, acting_as
from etl_craft.engine import transitions
from fixtures.metadata import (
    add_dependency,
    add_pipeline,
    add_task,
    finish_run,
    start_run,
    task_run,
)
from fixtures.run_scene import attempt

pytestmark = pytest.mark.browser


@pytest.fixture
def workspace(site):
    ctx, url = site
    owner = Actor("owner", ActorKind.USER)
    with acting_as(owner), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, "SI_SETUP")
        # The last setup task's name is longer than any fixed name column would hold.
        setups = [f"setup_{i:02}" for i in range(19)] + ["setup_19_reload_customer_staging_tables"]
        order = ["a", "b", "c", "d", *setups, "alert_a", "alert_z"]
        insertion = ["alert_z", "d", "c", "b", "a", *order[4:-2], "alert_a"]
        ids = {}
        for code in insertion:
            ids[code] = (
                add_task(conn, pipeline, code, handler="ALERT", ALERT_ON="FAILURE")
                if code.startswith("alert_")
                else add_task(conn, pipeline, code, SELECT_QUERY="SELECT 1")
            )
        for downstream, upstream in (("c", "a"), ("b", "a"), ("d", "c"), ("d", "b")):
            add_dependency(conn, pipeline, ids[downstream], ids[upstream])
        for code in order[4:-2]:
            add_dependency(conn, pipeline, ids[code], ids["d"])
        for _ in range(23):
            run = start_run(conn, pipeline)
            for code in order[:-2]:
                task_run(conn, ids[code], run)
            finish_run(conn, run)
        failed_run = start_run(conn, pipeline)
        summary = transitions.find_or_create_task_run(conn, ids["b"], failed_run).task_run_id
        first = attempt(conn, summary, fail="first warehouse refusal")
        second = attempt(conn, summary, fail="second warehouse refusal", previous=first)
        finish_run(conn, failed_run, "FAILED")
        current = start_run(conn, pipeline)
        summary = transitions.find_or_create_task_run(conn, ids["a"], current).task_run_id
        live = transitions.queue_attempt(conn, summary, owner)
        transitions.claim_attempt(
            conn,
            live,
            owner,
            owner="w1",
            lease_expires_at=datetime.now(UTC) + timedelta(minutes=5),
        )
        transitions.start_attempt(conn, live, owner, owner="w1")
        for run_id, task, number, attempt_id, message in (
            (current, "a", 1, live, "Preparing customer staging"),
            (failed_run, "b", 1, first, "ERROR first warehouse refusal"),
            (failed_run, "b", 2, second, "ERROR second warehouse refusal"),
        ):
            path = (
                ctx.config.log_dir
                / "project-1"
                / "SI_SETUP"
                / f"run-{run_id}"
                / f"{task}.attempt-{number}.log"
            )
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(message + "\n")
            conn.execute(
                text("UPDATE AUD_TASK_ATTEMPTS SET LOG_PATH=:path WHERE ATTEMPT_ID=:id"),
                {"path": str(path), "id": attempt_id},
            )
    return url, order, current, failed_run, first, second


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1440, 390])
def test_grid_order_alignment_and_exact_selection(workspace, scheme, width):
    url, order, current, failed, first, _ = workspace
    expect.set_options(timeout=12000)
    base = "/ui/projects/default/pipelines/SI_SETUP"
    with sync_playwright() as pw:
        browser, page, problems = open_page(
            pw, color_scheme=scheme, viewport={"width": width, "height": 900}
        )
        page.add_init_script(
            "Date.now = (() => { const now = Date.now; return () => now() - 40000; })();"
        )
        sign_in(page, url, base)
        grid = page.get_by_role("table", name="Run grid")
        expect(grid.get_by_role("rowheader")).to_have_text(order)
        # Every task name shows in full: the name column is as wide as its longest name.
        assert grid.evaluate(
            "(table) => [...table.tBodies[0].rows].every(row => "
            "row.cells[0].scrollWidth <= row.cells[0].clientWidth "
            "&& [...row.cells[0].querySelectorAll('span')]"
            ".every(s => s.scrollWidth <= s.clientWidth))"
        )
        # As many runs as fit the grid's width, never fewer than ten; the newest sits at the
        # right edge, scrolled into view.
        fits = grid.evaluate(
            "(table) => Math.floor((table.parentElement.clientWidth"
            " - table.querySelector('thead th').offsetWidth) / 18)"
        )
        runs = grid.get_by_role("link", name=re.compile(r"^Run #\d+"))
        expect(runs).to_have_count(max(fits, 10))
        assert grid.evaluate(
            "(table) => { const area = table.parentElement; "
            "return area.scrollLeft + area.clientWidth >= area.scrollWidth - 1; }"
        )
        grid.evaluate(
            "(table) => { table.parentElement.scrollTop = 80; "
            "table.parentElement.scrollLeft = 90; }"
        )
        assert grid.evaluate("""table => [...table.tBodies[0].rows].every(row => {
          const [header, cell] = row.cells;
          const top = header.getBoundingClientRect().top;
          return Math.abs(top - cell.getBoundingClientRect().top) < 1;
        })""")
        grid.get_by_role("link", name=re.compile(rf"^Run #{current}(?: |$)")).click()
        instances = page.get_by_role("table", name="Task instances")
        expect(instances.get_by_role("button")).to_have_text(order)
        expect(instances.get_by_role("cell", name="When the pipeline fails")).to_have_count(2)
        # The column shows only its bar; number, start time and duration are in its hover text.
        column = grid.get_by_role("link", name=re.compile(rf"^Run #{current}(?: |$)"))
        expect(column).to_have_attribute("title", re.compile(rf"^#{current} · .*\d{{2}}:\d{{2}}"))
        expect(column).to_have_text("")
        grid.evaluate("(table) => { table.parentElement.scrollTop = 0; }")
        grid.get_by_role("button", name=re.compile(rf"^a in run {current}:")).click()
        expect(page).to_have_url(re.compile(rf"run={current}&task=a"))
        task = page.get_by_role("region", name="Task a", exact=True)
        expect(task.get_by_role("heading", name="a", exact=True)).to_be_in_viewport()
        expect(task.get_by_role("tab", name="Logs")).to_have_attribute("aria-selected", "true")
        expect(task.get_by_text("Running", exact=True)).to_be_visible()
        expect(task.locator("time").first).not_to_contain_text(re.compile(r"^in "))
        expect(task.get_by_text("Preparing customer staging")).to_be_in_viewport()
        task.get_by_role("tab", name="Details").click()
        expect(task.get_by_text("Process details", exact=True)).to_have_count(0)
        task.get_by_role("tab", name="Logs").press("Enter")
        expect(task.get_by_text("Preparing customer staging")).to_be_visible()
        shoot(page, f"si-setup-running-{scheme}-{width}")
        page.goto(url + f"/ui/projects/default/runs/SI_SETUP/{failed}/tasks/b/attempts/{first}")
        expect(page).to_have_url(re.compile(rf"/pipelines/SI_SETUP\?run={failed}&task=b&try=1$"))
        expect(page.get_by_role("heading", name="b", exact=True)).to_be_in_viewport()
        expect(page.get_by_role("combobox", name="Try")).to_have_value("1")
        page.reload()
        expect(page.get_by_role("combobox", name="Try")).to_have_value("1")
        expect(page.get_by_role("tab", name="Try 1 failure")).to_be_visible()
        expect(page.get_by_text("ERROR first warehouse refusal")).to_be_in_viewport()
        shoot(page, f"si-setup-failed-{scheme}-{width}")
        assert not problems
        browser.close()


def test_pipeline_header_distinguishes_partial_runs_and_unscheduled_triggers(site):
    from etl_craft.engine.run_scopes import TaskSelection, create_manual_run

    ctx, url = site
    with acting_as(ctx.actor), ctx.engine.begin() as conn:
        upload = add_pipeline(conn, "UPLOAD_START")
        conn.execute(
            text("UPDATE CFG_PIPELINES SET STEWARDABLE_FLAG='Y' WHERE PIPELINE_ID=:id"),
            {"id": upload},
        )
        task = add_task(conn, upload, "LOAD")
        add_task(conn, upload, "CHECK")
        whole = start_run(conn, upload)
        finish_run(conn, whole, "SUCCESS")
        partial = create_manual_run(
            conn, upload, ctx.actor, TaskSelection((task,)), None, datetime.now(UTC).date()
        )
        finish_run(conn, partial, "FAILED")
        event = add_pipeline(conn, "EVENT_START")
        add_task(conn, event, "WAIT", handler="EVENT_WAIT")
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw)
        sign_in(page, url, f"/ui/projects/default/pipelines/UPLOAD_START?run={partial}")
        expect(page.get_by_text("On upload", exact=True)).to_be_visible()
        latest = page.get_by_text("Latest run", exact=True).locator("..")
        expect(latest).to_contain_text("Success")
        expect(page.get_by_text("1 of 2 tasks", exact=True)).to_be_visible()
        page.goto(url + "/ui/projects/default/pipelines/EVENT_START")
        expect(page.get_by_text("Waits for object events", exact=True)).to_be_visible()
        assert not problems
        browser.close()


def test_checklist_filters_pick_tasks_task_states_and_run_states(workspace):
    url, order, _current, failed, _first, _ = workspace
    expect.set_options(timeout=12000)
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1440, "height": 900})
        sign_in(page, url, f"/ui/projects/default/pipelines/SI_SETUP?run={failed}")
        grid = page.get_by_role("table", name="Run grid")
        expect(grid.get_by_role("rowheader")).to_have_text(order)

        # Tasks: an Excel-style checklist with search and Select all.
        page.get_by_role("button", name=re.compile("^Tasks")).click()
        page.get_by_label("Search tasks").fill("setup_0")
        select_all = page.get_by_role("checkbox", name="Select all matches")
        select_all.click()  # the tick follows the URL, so wait for it rather than check()
        expect(select_all).to_be_checked()
        page.keyboard.press("Escape")
        expect(grid.get_by_role("rowheader")).to_have_text([f"setup_{i:02}" for i in range(10)])
        page.get_by_role("button", name=re.compile(r"^Tasks \(10 selected\)")).click()
        page.get_by_role("button", name="Clear").click()
        page.keyboard.press("Escape")
        expect(grid.get_by_role("rowheader")).to_have_text(order)

        # Task status reads the selected run's column: only b failed in it.
        page.get_by_role("button", name=re.compile(rf"^Task status in #{failed}")).click()
        failed_box = page.get_by_role("checkbox", name="Failed")
        failed_box.click()
        expect(failed_box).to_be_checked()
        page.keyboard.press("Escape")
        expect(grid.get_by_role("rowheader")).to_have_text(["b"])
        assert "task_status=FAILED" in page.url

        # Filters stay: leaving the pipeline and opening it again from a plain link restores them.
        page.goto(url + "/ui/projects/default/pipelines")
        page.goto(url + f"/ui/projects/default/pipelines/SI_SETUP?run={failed}")
        expect(grid.get_by_role("rowheader")).to_have_text(["b"])
        assert "task_status=FAILED" in page.url

        # Run status is applied by the server: only the failed run remains as a column.
        page.goto(url + "/ui/projects/default/pipelines/SI_SETUP?run_status=FAILED")
        expect(grid.locator("thead a[title]")).to_have_count(1)
        expect(grid.get_by_role("link", name=re.compile(rf"^Run #{failed}(?: |$)"))).to_be_visible()

        # Signing out forgets them.
        page.get_by_role("button", name=re.compile("^Account menu")).click()
        page.get_by_role("menuitem", name="Sign out").click()
        page.wait_for_url(re.compile("/ui/signin"))
        assert (
            page.evaluate(
                "() => Object.keys(localStorage).filter(k => k.startsWith('etl-craft.filters.'))"
            )
            == []
        )
        assert not problems
        browser.close()


def test_grid_and_selected_task_follow_the_engine_without_a_reload(site):
    ctx, url = site
    owner = Actor("owner", ActorKind.USER)
    with acting_as(owner), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, "LIVE_GRID")
        load = add_task(conn, pipeline, "load", SELECT_QUERY="SELECT 1")
        run = start_run(conn, pipeline)
        task_run(conn, load, run, "IN-PROGRESS")
    expect.set_options(timeout=40000)
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw)
        sign_in(page, url, f"/ui/projects/default/pipelines/LIVE_GRID?run={run}&task=load")
        grid = page.get_by_role("table", name="Run grid")
        cell = grid.get_by_role("button", name=re.compile(rf"^load in run {run}:"))
        expect(cell).to_have_accessible_name(re.compile("running$"))
        with acting_as(owner), ctx.engine.begin() as conn:
            task_run(conn, load, run, "SUCCESS")
            finish_run(conn, run)
        # No reload: the polling queries bring the new states to the grid and the task header.
        expect(cell).to_have_accessible_name(re.compile("success$"))
        task = page.get_by_role("region", name="Task load", exact=True)
        expect(task.get_by_text("Success", exact=True)).to_be_visible()
        assert not problems
        browser.close()


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("width", [1440, 390])
def test_successful_run_shows_its_tolerated_failure(site, scheme, width):
    ctx, url = site
    with acting_as(Actor("owner", ActorKind.USER)), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, "OPTIONAL")
        optional = add_task(conn, pipeline, "optional", FAIL_PIPELINE_IF_FAILED="N")
        fallback = add_task(conn, pipeline, "fallback")
        add_dependency(conn, pipeline, fallback, optional, "FAILURE")
        run = start_run(conn, pipeline)
        task_run(conn, optional, run, "FAILED")
        task_run(conn, fallback, run, "SUCCESS")
        finish_run(conn, run)
    with sync_playwright() as pw:
        browser, page, _ = open_page(
            pw, color_scheme=scheme, viewport={"width": width, "height": 900}
        )
        sign_in(page, url, f"/ui/projects/default/runs/OPTIONAL/{run}")
        summary = page.get_by_role("region", name="Tolerated failures")
        expect(summary.get_by_text("optional", exact=True)).to_be_visible()
        graph = page.get_by_role("group", name="Task graph")
        expect(
            graph.get_by_title("Failure of this task does not fail the pipeline run")
        ).to_be_visible()
        shoot(page, f"tolerated-failure-{scheme}-{width}")
        browser.close()


def test_details_beside_the_grid_step_up_expand_and_keep_the_grid_in_place(workspace):
    url, _, _, failed, _, _ = workspace
    done = failed - 1  # every task ran once and succeeded
    base = "/ui/projects/default/pipelines/SI_SETUP"
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1440, "height": 800})
        sign_in(page, url, base)
        grid = page.get_by_role("table", name="Run grid")
        details = page.get_by_role("region", name="Details", exact=True)
        # With nothing selected the details show the pipeline's own tabs.
        expect(details.get_by_role("tab", name="Overview")).to_be_visible()
        area = grid.locator("xpath=..")
        area.evaluate("(a) => { a.scrollTop = 60; }")  # rows a to c scroll out of view
        place = area.evaluate("(a) => [a.scrollTop, a.scrollLeft]")
        grid.get_by_role("button", name=re.compile(rf"^setup_02 in run {done}:")).click()
        expect(page).to_have_url(re.compile(rf"run={done}&task=setup_02$"))
        expect(details.get_by_role("heading", name="setup_02", exact=True)).to_be_visible()
        assert area.evaluate("(a) => [a.scrollTop, a.scrollLeft]") == place
        # The selected task's row and run's column are tinted; other cells are not.
        tint = grid.evaluate(
            """(table, [task, other, run]) => {
              const cell = (name, id) => [...table.querySelectorAll('td button')].find(
                (b) => b.getAttribute('aria-label').startsWith(`${name} in run ${id}:`)
              ).parentElement;
              const bg = (element) => getComputedStyle(element).backgroundColor;
              const row = (name) => [...table.tBodies[0].rows].find(r => r.cells[0].title === name);
              return [bg(row(task)), bg(cell(other, run)), bg(row(other))];
            }""",
            ["setup_02", "setup_03", done],
        )
        assert tint[0] == tint[1] != tint[2], tint
        # Expanding covers the grid; Escape restores it, its position and the focus.
        expand = details.get_by_role("button", name="Expand the details")
        expand.click()
        expect(grid).not_to_be_visible()
        assert details.bounding_box()["height"] > 450  # the details take the grid's height
        page.keyboard.press("Escape")
        expect(grid).to_be_visible()
        expect(expand).to_be_focused()
        assert area.evaluate("(a) => [a.scrollTop, a.scrollLeft]") == place
        # A chosen try shows in the task itself, with its failure as a tab: no panel within a
        # panel. Escape steps up one level at a time.
        area.evaluate("(a) => { a.scrollTop = 0; }")
        grid.get_by_role("button", name=re.compile(rf"^b in run {failed}:")).click()
        expect(details.get_by_role("heading", name="b", exact=True)).to_be_visible()
        details.get_by_role("tab", name="Attempts").click()
        details.get_by_role("button", name="Try 1", exact=True).click()
        failure = details.get_by_role("tab", name="Try 1 failure")
        expect(failure).to_be_visible()
        expect(details.get_by_role("complementary")).to_have_count(0)
        failure.click()
        expect(details.get_by_role("tabpanel")).to_contain_text("first warehouse refusal")
        details.get_by_role("heading", name="b", exact=True).click()
        page.keyboard.press("Escape")
        expect(failure).to_have_count(0)
        expect(page).to_have_url(re.compile(rf"run={failed}&task=b$"))
        details.get_by_role("tab", name="Logs").focus()
        page.keyboard.press("Escape")
        expect(page).to_have_url(re.compile(rf"run={failed}$"))
        expect(details.get_by_role("table", name="Task instances")).to_be_visible()
        # The run's own log and its recorded details are tabs of the run, never empty.
        details.get_by_role("tab", name="Log", exact=True).click()
        expect(details.get_by_role("table", name="Run log")).to_contain_text("Run started")
        details.get_by_role("tab", name="Details", exact=True).click()
        expect(details.get_by_role("tabpanel")).to_contain_text("Run key")
        expect(details.get_by_role("tabpanel")).to_contain_text(f"#{failed}")
        details.get_by_role("tab", name="Task instances", exact=True).click()
        details.get_by_role("tab", name="Task instances").focus()
        page.keyboard.press("Escape")
        expect(page).to_have_url(re.compile(rf"{base}$"))
        # The details sit beside the grid; a new selection replaces the pipeline overview.
        grid_box, details_box = grid.bounding_box(), details.bounding_box()
        assert details_box["x"] >= grid_box["x"] + grid_box["width"] - 1
        grid.get_by_role("button", name=re.compile(rf"^setup_03 in run {done}:")).click()
        expect(details.get_by_role("heading", name="setup_03", exact=True)).to_be_visible()
        assert not problems
        browser.close()


def test_older_runs_page_fills_the_grid_with_the_oldest_runs(site):
    ctx, url = site
    owner = Actor("owner", ActorKind.USER)
    with acting_as(owner), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, "PAGED_GRID")
        load = add_task(conn, pipeline, "load", SELECT_QUERY="SELECT 1")
        first = None
        for _ in range(29):
            run = start_run(conn, pipeline)
            first = first or run
            task_run(conn, load, run, "SUCCESS")
            finish_run(conn, run)
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1440, "height": 900})
        # Twenty columns: the newest page shows 20 runs, and 9 older ones remain.
        sign_in(page, url, "/ui/projects/default/pipelines/PAGED_GRID?runs=20")
        grid = page.get_by_role("table", name="Run grid")
        cells = grid.get_by_role("button", name=re.compile(r"^load in run \d+:"))
        expect(cells).to_have_count(20)
        page.get_by_role("button", name="Older runs", exact=True).click()
        # The oldest page still fills all twenty columns, ending at the first run.
        expect(
            grid.get_by_role("button", name=re.compile(rf"^load in run {first}:"))
        ).to_be_visible()
        expect(cells).to_have_count(20)
        expect(page.get_by_role("button", name="Older runs", exact=True)).to_be_disabled()
        assert not problems
        browser.close()
