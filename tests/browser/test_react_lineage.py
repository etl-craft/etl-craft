"""Catalog lineage in the new interface: re-parse it, rebuild the catalog, read the traced paths."""

import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import TimeoutError as BrowserTimeout
from playwright.sync_api import expect, sync_playwright
from test_react_ui import open_page, sign_in

from etl_craft.core.actor import Actor, ActorKind, acting_as
from etl_craft.core.enums import ActionName, ApiRole
from fixtures.actions import act
from fixtures.metadata import add_pipeline, add_task

pytestmark = pytest.mark.browser


def shoot(page, name):
    shots = os.environ.get("ETL_CRAFT_UI_SCREENSHOTS")
    if shots:
        page.wait_for_function("""() => [...document.querySelectorAll('.diagram-body, .view-key')]
            .every(element=>element.getAnimations().every(animation=>animation.playState==='finished'))
        """)
        Path(shots).mkdir(parents=True, exist_ok=True)
        if name.startswith("catalog-flow"):
            page.get_by_role("group", name="Task graph", exact=True).screenshot(
                path=f"{shots}/{name}.png"
            )
        else:
            page.screenshot(path=f"{shots}/{name}.png", full_page=True)


@pytest.fixture
def chain(site):
    """INGEST stages raw orders, SALES converts them to dollars, MART sums them."""
    ctx, url = site
    with acting_as(Actor("owner", ActorKind.USER)), ctx.engine.begin() as conn:
        from fixtures.metadata import add_source_column

        for table, columns in [
            ("raw.orders", [("id", "BIGINT"), ("amt", "BIGINT"), ("currency", "VARCHAR")]),
            ("ref.rates", [("currency", "VARCHAR"), ("rate", "BIGINT")]),
        ]:
            for position, (name, data_type) in enumerate(columns, 1):
                add_source_column(conn, table, name, data_type, position)
        ingest = add_pipeline(conn, "INGEST")
        add_task(
            conn,
            ingest,
            "stage",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT="staging.orders",
            SELECT_QUERY="SELECT id, amt AS amount, currency FROM raw.orders",
        )
        sales = add_pipeline(conn, "SALES")
        add_task(
            conn,
            sales,
            "convert",
            SQL_ACTION="OVERWRITE_TABLE",
            TARGET_OBJECT="sales.orders",
            SELECT_QUERY=(
                "SELECT o.id, o.amount * r.rate AS amount_usd "
                "FROM staging.orders o JOIN ref.rates r ON r.currency = o.currency"
            ),
        )
        mart = add_pipeline(conn, "MART")
        add_task(
            conn,
            mart,
            "daily",
            SQL_ACTION="OVERWRITE_TABLE",
            TARGET_OBJECT="mart.daily",
            SELECT_QUERY="SELECT SUM(amount_usd) AS total FROM sales.orders",
        )
    return ctx, url


def rebuild(page):
    page.get_by_role("button", name="Rebuild catalog").click()
    page.get_by_role("dialog").get_by_role("button", name="Rebuild catalog").click()
    expect(page.get_by_role("tree", name="Catalog objects")).to_be_visible()


@pytest.mark.parametrize("theme,width", (("light", 1440), ("dark", 1440), ("light", 390)))
def test_rebuild_catalog_uses_server_availability(chain, theme, width):
    ctx, url = chain
    act(ctx, ActionName.GENERATE_DOCS)
    act(
        ctx,
        ActionName.ACCOUNT_ADD,
        name="builder",
        role=ApiRole.DEVELOPER,
        password="correct horse battery",
    )
    act(
        ctx,
        ActionName.ACCESS_GRANT,
        project="default",
        account="builder",
        role="CAN_MANAGE",
        reason="Allow catalog rebuild",
    )
    with sync_playwright() as pw:
        browser, viewer, problems = open_page(pw, viewport={"width": width, "height": 1000})
        viewer.emulate_media(color_scheme=theme)
        sign_in(viewer, url, "/ui/projects/default/catalog", name="alice")
        button = viewer.get_by_role("button", name="Rebuild catalog")
        expect(button).to_be_disabled()
        expect(button).to_have_accessible_description(re.compile("expected CAN_MANAGE"))
        expect(viewer.get_by_role("tooltip")).to_have_count(0)
        button.hover()
        expect(viewer.get_by_role("tooltip")).to_contain_text("expected CAN_MANAGE")
        shoot(viewer, f"s7at-catalog-{theme}-{width}")
        assert not problems
        browser.close()

        browser, builder, problems = open_page(pw, viewport={"width": width, "height": 1000})
        builder.emulate_media(color_scheme=theme)
        sign_in(builder, url, "/ui/projects/default/catalog", name="builder")
        expect(builder.get_by_role("button", name="Rebuild catalog")).to_be_enabled()
        builder.get_by_role("button", name="Rebuild catalog").click()
        builder.get_by_role("dialog").get_by_role("button", name="Rebuild catalog").click()
        expect(
            builder.get_by_role("status").filter(has_text="The catalog was rebuilt.")
        ).to_be_visible()
        assert not problems
        browser.close()


def squashed(locator):
    return " ".join(locator.inner_text().split())


def test_refreshing_and_rebuilding_shows_the_traced_chain_and_the_api_agrees(chain):
    _, url = chain
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1280, "height": 1000})
        sign_in(page, url, "/ui/projects/default/catalog")
        page.get_by_role("button", name="More catalog actions").click()
        page.get_by_role("menuitem").filter(has_text="Re-parse lineage").click()
        page.get_by_role("dialog").get_by_role("button", name="Re-parse lineage").click()
        done = page.get_by_role("status").filter(has_text="Lineage re-parsed: 3 task(s) traced.")
        expect(done).to_be_visible()
        expect(page.get_by_text("3 of 3 task(s) traced")).to_be_visible()
        rebuild(page)

        # the explorer names the same writers and readers
        tree = page.get_by_role("tree", name="Catalog objects")
        expect(tree.get_by_text("Warehouse (", exact=False)).to_be_visible()
        expect(page.get_by_text("Untraced", exact=False)).to_have_count(0)
        tree.get_by_role("treeitem", name=re.compile("^sales")).click()
        tree.get_by_role("treeitem", name="orders", exact=True).click()
        expect(page.get_by_role("heading", name="orders")).to_be_visible()
        about = page.get_by_label("About this table")
        expect(about.get_by_role("link", name="SALES.convert")).to_be_visible()
        expect(about.get_by_role("link", name="MART.daily")).to_be_visible()
        page.get_by_role("tab", name="Lineage diagram", exact=True).click()
        graph = page.get_by_role("group", name="Lineage diagram")
        expect(graph).to_be_visible()
        # narrowing the graph redraws it: no leftover edge to a table that is no longer drawn
        page.get_by_label("Direction").select_option("down")
        page.get_by_label("Depth").select_option("1")
        expect(graph.locator(".react-flow__node")).to_have_count(2)
        expect(graph.locator(".react-flow__edge")).to_have_count(1)
        page.get_by_role("tab", name="Column sources").click()
        lineage = page.get_by_role("table", name="Column sources")
        expect(lineage).to_contain_text("staging.orders.amount")
        expect(lineage).to_contain_text("ref.rates.rate")
        expect(lineage).to_contain_text("SALES.convert")
        shoot(page, "catalog-table")

        # the same trace through the action the command line uses, column by column
        api = url + "/api/v1/projects/default/lineage"
        column = page.request.get(api + "?table=mart.daily&column=total&direction=UPSTREAM").json()
        edges = {
            (depth, e["target_object"], e["target_column"], e["source_object"], e["source_column"])
            for depth, e in column["upstream_columns"]
        }
        assert edges == {
            (1, "mart.daily", "total", "sales.orders", "amount_usd"),
            (2, "sales.orders", "amount_usd", "ref.rates", "rate"),
            (2, "sales.orders", "amount_usd", "staging.orders", "amount"),
            (3, "staging.orders", "amount", "raw.orders", "amt"),
        }
        assert column["failed"] is False
        tables = page.request.get(api + "?table=raw.orders&direction=DOWNSTREAM").json()
        assert tables["downstream_tables"] == [
            [1, "staging.orders", "INGEST.stage"],
            [2, "sales.orders", "SALES.convert"],
            [3, "mart.daily", "MART.daily"],
        ]
        upstream = page.request.get(api + "?table=mart.daily&direction=UPSTREAM").json()
        assert {(depth, name) for depth, name, _ in upstream["upstream_tables"]} == {
            (1, "sales.orders"),
            (2, "staging.orders"),
            (2, "ref.rates"),
            (3, "raw.orders"),
        }
        # the only console noise allowed is the server saying the catalog is not generated yet
        assert [p for p in problems if "status of 404" not in p] == []
        browser.close()


def test_a_task_that_cannot_be_traced_is_named_with_its_reason_and_counted(chain):
    ctx, url = chain
    with acting_as(Actor("owner", ActorKind.USER)), ctx.engine.begin() as conn:
        broken = add_pipeline(conn, "BROKEN")
        add_task(
            conn,
            broken,
            "oops",
            SQL_ACTION="OVERWRITE_TABLE",
            TARGET_OBJECT="bad.t",
            SELECT_QUERY="SELEC FROM WHERE",
        )
    with sync_playwright() as pw:
        browser, page, _ = open_page(pw, viewport={"width": 1280, "height": 1000})
        sign_in(page, url, "/ui/projects/default/catalog")
        page.get_by_role("button", name="More catalog actions").click()
        page.get_by_role("menuitem").filter(has_text="Re-parse lineage").click()
        page.get_by_role("dialog").get_by_role("button", name="Re-parse lineage").click()
        said = page.get_by_role("status").filter(has_text="Lineage re-parsed with errors")
        expect(said).to_contain_text("3 of 4 task(s) traced; 1 could not be traced")
        untraced = page.get_by_role("list", name="Tasks that could not be traced")
        expect(untraced).to_contain_text("BROKEN.oops")
        expect(untraced).to_contain_text("must be a read-only SELECT")
        shoot(page, "catalog-lineage-errors")
        rebuild(page)
        expect(page.get_by_role("tree", name="Catalog objects")).to_be_visible()
        for path in ("tasks/BROKEN.oops?tab=lineage", "tables/bad.t?tab=columns"):
            page.goto(url + "/ui/projects/default/catalog/" + path)
            expect(page.get_by_role("tabpanel")).to_contain_text("must be a read-only SELECT")
            expect(page.get_by_role("tabpanel")).to_contain_text("BROKEN.oops")
        browser.close()


def test_all_tables_lists_every_table_and_filters_by_name(chain):
    _, url = chain
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1280, "height": 1000})
        sign_in(page, url, "/ui/projects/default/catalog")
        page.get_by_role("button", name="More catalog actions").click()
        page.get_by_role("menuitem").filter(has_text="Re-parse lineage").click()
        page.get_by_role("dialog").get_by_role("button", name="Re-parse lineage").click()
        expect(page.get_by_role("status").filter(has_text="Lineage re-parsed")).to_be_visible()
        rebuild(page)
        page.get_by_role("tree", name="Catalog objects").get_by_role(
            "treeitem", name="All tables"
        ).click()
        table = page.get_by_role("table", name="All tables")
        expect(table.get_by_role("link", name="sales.orders")).to_be_visible()
        expect(table.get_by_role("link", name="mart.daily")).to_be_visible()
        page.get_by_label("Find a table").fill("mart")
        expect(table.get_by_role("link", name="sales.orders")).to_have_count(0)
        expect(table.get_by_role("link", name="mart.daily")).to_be_visible()
        # a table's page leads with how fresh and how checked it is
        table.get_by_role("link", name="mart.daily").click()
        summary = page.locator("dl").filter(has=page.get_by_text("Open gaps", exact=True))
        expect(summary.get_by_text("Last written", exact=True)).to_be_visible()
        expect(summary.get_by_text("Open gaps", exact=True)).to_be_visible()
        page.get_by_role("tab", name="Lineage diagram", exact=True).click()
        page.get_by_role("button", name="List", exact=True).click()
        expect(
            page.get_by_role("table", name="Upstream and downstream tables").get_by_role(
                "link", name="sales.orders"
            )
        ).to_be_visible()
        assert [p for p in problems if "status of 404" not in p] == []
        browser.close()


@pytest.fixture
def mappings(site):
    from etl_craft.services.catalog.collect import build_catalog
    from etl_craft.services.catalog.site import write_site
    from etl_craft.services.operations.documents import docs_folder
    from fixtures.metadata import add_dependency, add_pipeline_dependency, add_source_column

    ctx, url = site
    with acting_as(ctx.actor), ctx.engine.begin() as conn:
        upstream = add_pipeline(conn, "EXTRACT")
        pipeline = add_pipeline(conn, "ORDERS")
        from sqlalchemy import text

        conn.execute(
            text("UPDATE CFG_PIPELINES SET RUN_SCHEDULE='0 6 * * *' WHERE PIPELINE_ID=:pipeline"),
            {"pipeline": pipeline},
        )
        downstream = add_pipeline(conn, "REPORT")
        add_pipeline_dependency(conn, pipeline, upstream, "HAS_DATA")
        add_pipeline_dependency(conn, downstream, pipeline)
        for table, names in [
            ("raw.orders", ["id", "amount"]),
            ("mart.orders", ["id", "amount"]),
            ("raw.accounts", ["id"]),
            ("ref.rates", ["id", "factor"]),
        ]:
            for position, name in enumerate(names, 1):
                add_source_column(conn, table, name, "BIGINT", position)
        for position in range(3, 13):
            add_source_column(conn, "raw.orders", f"extra_{position}", "BIGINT", position)
        extract = add_task(
            conn,
            pipeline,
            "extract",
            "PYTHON",
            TARGET_OBJECT="raw.accounts",
            SCRIPT_FILE="extract.py",
            LINEAGE_SOURCE="salesforce.Account",
            LINEAGE_COLUMNS="Id:id",
        )
        load = add_task(
            conn,
            pipeline,
            "load",
            SQL_ACTION="SCD2_MERGE",
            TARGET_OBJECT="mart.orders",
            SELECT_QUERY=(
                "SELECT o.id, o.amount * r.factor AS amount FROM raw.orders o "
                "JOIN ref.rates r ON o.id=r.id WHERE o.amount > 0"
            ),
            MERGE_KEY="id",
            MERGE_COMPARE_COLUMNS="amount",
            RETRIES="3",
            TASK_TIMEOUT_SECONDS="1800",
        )
        add_task(
            conn,
            pipeline,
            "cleanup",
            "PYTHON",
            SCRIPT_KIND="UTILITY",
            SCRIPT_FILE="cleanup.py",
            TARGET_OBJECT="mart.orders",
        )
        add_dependency(conn, pipeline, load, extract, "HAS_DATA")
        disabled = add_task(
            conn, pipeline, "disabled", "PYTHON", SCRIPT_KIND="UTILITY", SCRIPT_FILE="disabled.py"
        )
        conn.execute(
            text("UPDATE CFG_TASKS SET ACTIVE_FLAG='N' WHERE TASK_ID=:task"), {"task": disabled}
        )
        from etl_craft.core.enums import RunStatus
        from etl_craft.engine import transitions
        from fixtures.metadata import start_run

        run = start_run(conn, pipeline)
        conn.execute(
            text(
                "INSERT INTO AUD_TASK_RUN_LOG(PIPELINE_RUN_ID,TASK_ID,STATUS,START_DATE,END_DATE) "
                "VALUES(:run,:task,'SUCCESS',CURRENT_TIMESTAMP,CURRENT_TIMESTAMP)"
            ),
            {"run": run, "task": load},
        )
        transitions.finalize_pipeline_run(conn, run, RunStatus.SUCCESS)
    with acting_as(ctx.actor):
        write_site(build_catalog(ctx.engine, ctx.config), ctx.config, docs_folder(ctx.config))
    return ctx, url


# Text stays readable, so a wide diagram pans: its first column must always be whole.
FIRST_COLUMN_WHOLE = """label => {
    const canvas=document.querySelector(`[aria-label="${label}"] .react-flow`);
    const pane=canvas.getBoundingClientRect();
    const nodes=[...canvas.querySelectorAll('.react-flow__node')];
    const boxes=nodes.map(node=>node.getBoundingClientRect());
    const first=Math.min(...boxes.map(box=>box.left));
    return boxes.length>0 && boxes.filter(box=>box.left<=first+1).every(box=>
        box.left>=pane.left-1 && box.right<=pane.right+1
        && box.top>=pane.top-1 && box.bottom<=pane.bottom+1);
}"""


def uniform_graph_nodes(page):
    """Text stays readable: the whole flow fits without the tree; a phone keeps column one whole."""
    phone = page.viewport_size["width"] < 640
    full = page.get_by_role("button", name="Collapse catalog sidebar", exact=True)
    hid = not phone and full.is_visible()
    if hid:
        full.click()
    check = """arg => {
        const canvas=document.querySelector('[aria-label="Task graph"] .react-flow');
        const nodes=[...canvas.querySelectorAll('.react-flow__node')];
        const pane=canvas.getBoundingClientRect();
        const boxes=nodes.map(node=>node.getBoundingClientRect());
        const first=Math.min(...boxes.map(box=>box.left));
        return nodes.length>1 && boxes.every(box=>
            (arg.phone ? box.left>first+1 || box.right<=pane.right+1 : box.right<=pane.right+1)
            && box.left>=pane.left-1 && box.top>=pane.top-1 && box.bottom<=pane.bottom+1);
    }"""
    try:
        page.wait_for_function(check, arg={"phone": phone})
    except BrowserTimeout:
        page.screenshot(path="/tmp/catalog-flow/fit-failure.png")
        pytest.fail(
            str(
                page.evaluate("""() => {
            const canvas=document.querySelector('[aria-label="Task graph"] .react-flow');
            const pane=canvas.getBoundingClientRect();
            return {pane:pane.toJSON(),nodes:[...canvas.querySelectorAll(".react-flow__node")]
                .map(node=>({id:node.dataset.id,box:node.getBoundingClientRect().toJSON()}))};
        }""")
            )
        )
    if hid:
        page.get_by_role("button", name="Expand catalog sidebar", exact=True).click()


@pytest.mark.parametrize(
    "appearance,width", [("light", 1280), ("dark", 1280), ("light", 390), ("dark", 390)]
)
def test_native_flow_mapping_provenance_and_keyboard(mappings, appearance, width):
    _, url = mappings
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": width, "height": 1000})
        page.emulate_media(color_scheme=appearance)
        sign_in(page, url, "/ui/projects/default/catalog/pipelines/ORDERS?tab=lineage")
        expect(page.get_by_role("group", name="Task graph")).to_be_visible()
        key = page.get_by_role("button", name="Key", exact=True)
        if key.get_attribute("aria-expanded") != "true":
            key.click()  # a phone starts with the key closed
        panel = page.get_by_role("region", name="View key", exact=True)
        expect(panel.get_by_role("rowheader", name="Succeeded", exact=True)).to_be_visible()
        panel.get_by_role("button", name="Close key", exact=True).click()
        expect(page.locator('[data-id="load"]')).to_be_visible()
        expect(page.locator('[data-id="disabled"] [data-focus]')).to_have_css("opacity", "0.4")
        uniform_graph_nodes(page)
        load_node = page.locator('[data-id="load"]')
        expect(load_node.locator(".lucide-history")).to_be_visible()
        expect(page.locator('[data-id^="Schedule:"] .lucide-calendar-clock')).to_be_visible()
        expect(page.locator('[data-id^="Schedule:"] strong')).to_have_attribute(
            "title", "0 6 * * *"
        )
        expect(page.locator('[data-id^="Schedule:"] strong')).to_have_text("Daily at 06:00")
        expect(page.locator('[data-id^="Upstream:"] strong')).not_to_contain_text("Upstream:")
        page.get_by_role("button", name="Expand cleanup", exact=True).click()
        page.wait_for_function("""() => {
            const graph=document.querySelector('[aria-label="Task graph"]');
            const nodes=[...graph.querySelectorAll('.react-flow__node')];
            const bounds=nodes.map(node=>node.getBoundingClientRect());
            return bounds.every((box,index)=>bounds.slice(index+1).every(other=>
                box.right<=other.left+1 || other.right<=box.left+1
                || box.bottom<=other.top+1 || other.bottom<=box.top+1));
        }""")
        page.get_by_role("button", name="Collapse cleanup", exact=True).click()
        page.get_by_role("button", name="Expand all", exact=True).click()
        uniform_graph_nodes(page)
        expect(
            page.locator('[data-id="disabled"]').get_by_text("Inactive", exact=True)
        ).to_be_visible()
        shoot(page, f"catalog-flow-expanded-{appearance}-{width}")
        expect(load_node.get_by_text("mart.orders", exact=True)).to_be_visible()
        page.get_by_role("button", name="Collapse all", exact=True).click()
        expect(load_node.get_by_text("mart.orders", exact=True)).to_have_count(0)
        page.get_by_role("button", name="Expand load", exact=True).click()
        expect(load_node.get_by_text("mart.orders", exact=True)).to_be_visible()
        page.get_by_role("button", name="Collapse load", exact=True).click()
        page.get_by_role("switch", name="Show last-run status", exact=True).check()
        expect(load_node.locator(".lucide-history")).to_be_visible()
        expect(page.locator('[data-id="load"]')).to_contain_text("Success")
        load_node.focus()
        load_node.press("ArrowRight")
        load_node.focus()
        expect(load_node).to_be_focused()
        expect(load_node).to_have_css("outline-style", "solid")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        shoot(page, f"catalog-flow-{appearance}-{width}")
        load_node.press("Enter")
        expect(page.get_by_role("complementary", name="Task definition")).to_be_visible()
        page.get_by_role("link", name="Open mapping", exact=True).click()
        diagram = page.get_by_label("Task mapping diagram")
        expect(diagram).to_be_visible()
        expect(diagram.locator("path.react-flow__edge-path").first).to_have_attribute(
            "marker-end", re.compile("url")
        )
        expect(
            diagram.locator('[data-id="step:0"] [data-port="raw.orders.amount"]')
        ).to_be_attached()
        page.get_by_role("button", name="Collapse all", exact=True).click()
        expect(diagram.locator("[data-port]")).to_have_count(0)
        shoot(page, f"catalog-mapping-collapsed-{appearance}-{width}")
        page.get_by_role("button", name="Expand raw.orders", exact=True).click()
        expect(
            diagram.locator('[data-id="source:raw.orders"] [data-port="amount"]')
        ).to_be_visible()
        expect(diagram.locator('[data-id="target:mart.orders"] [data-port]')).to_have_count(0)
        page.get_by_role("button", name="Expand all", exact=True).click()
        page.get_by_role("button", name="Fit view", exact=True).click()
        page.wait_for_function(FIRST_COLUMN_WHOLE, arg="Task mapping diagram")
        page.get_by_role("button", name="Reset zoom", exact=True).click()
        expect(diagram.locator(".react-flow__viewport")).to_have_css(
            "transform", re.compile(r"matrix\(1, 0, 0, 1,")
        )
        page.get_by_role("button", name="Fit view", exact=True).click()
        page.get_by_role("button", name="Show all columns", exact=True).click()
        page.wait_for_function("""() => {
            const first = document.querySelector('[data-id="source:raw.orders"]');
            const second = document.querySelector('[data-id="source:ref.rates"]');
            return first && second
                && first.getBoundingClientRect().bottom <= second.getBoundingClientRect().top;
        }""")
        page.get_by_role("button", name="Used columns", exact=True).click()
        page.get_by_role("button", name="Fit view", exact=True).click()
        target = diagram.locator('[data-id="target:mart.orders"]').get_by_role(
            "button", name="amount", exact=False
        )
        target.click()
        page.wait_for_function(FIRST_COLUMN_WHOLE, arg="Task mapping diagram")
        expect(
            diagram.locator('[data-id="source:raw.orders"]').get_by_role(
                "button", name="amount", exact=False
            )
        ).to_have_class(re.compile("ring-2"))
        expect(diagram.locator('[data-id="expression"] button.ring-2')).to_have_count(3)
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        shoot(
            page,
            f"catalog-mapping-derived{'-diagram' if width == 390 else ''}-{appearance}-{width}",
        )
        page.get_by_role("textbox", name="Find a column", exact=True).fill("factor")
        expect(
            diagram.locator('[data-id="source:ref.rates"]').get_by_role(
                "button", name="factor", exact=False
            )
        ).to_be_visible()
        expect(target).to_be_visible()
        page.get_by_role("textbox", name="Find a column", exact=True).fill("")
        page.goto(url + "/ui/projects/default/catalog/tasks/ORDERS.extract?tab=mapping")
        expect(page.get_by_role("note")).to_contain_text("doesn't verify")
        expect(
            page.get_by_label("Task mapping diagram").get_by_text("Declared", exact=True).first
        ).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        shoot(
            page,
            f"catalog-mapping-declared{'-diagram' if width == 390 else ''}-{appearance}-{width}",
        )
        page.goto(url + "/ui/projects/default/catalog/tasks/ORDERS.cleanup?tab=mapping")
        expect(page.get_by_role("note")).to_contain_text("arbitrary code")
        expect(page.get_by_role("toolbar")).to_have_count(0)
        expect(page.get_by_label("Task mapping diagram")).to_have_count(0)
        expect(page.get_by_role("alert")).to_have_count(0)
        shoot(page, f"catalog-mapping-unavailable-{appearance}-{width}")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert problems == []
        browser.close()


@pytest.mark.parametrize("appearance", ["light", "dark"])
@pytest.mark.parametrize("width", [1280, 1024, 390])
def test_catalog_readability_floating_key_and_catalog_sidebar(mappings, appearance, width):
    _, url = mappings
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": width, "height": 1000})
        page.emulate_media(color_scheme=appearance)
        sign_in(page, url, "/ui/projects/default/catalog/pipelines/ORDERS?tab=lineage")
        for path, label in [
            ("pipelines/ORDERS?tab=lineage", "Task graph"),
            ("tasks/ORDERS.load?tab=mapping", "Task mapping diagram"),
        ]:
            page.goto(f"{url}/ui/projects/default/catalog/{path}")
            canvas = (
                page.get_by_role("group", name=label, exact=True)
                if label == "Task graph"
                else page.get_by_label(label, exact=True)
            )
            expect(canvas).to_be_visible()
            page.get_by_role("button", name="Reset zoom", exact=True).click()
            page.wait_for_function(
                """label=>{
                const canvas=document.querySelector(`[aria-label="${label}"]`);
                const viewport=canvas.querySelector('.react-flow__viewport');
                if(!viewport)return false;
                const zoom=new DOMMatrix(getComputedStyle(viewport).transform).a;
                const selector='.react-flow__node strong, .react-flow__node [data-port] button';
                const labels=[...canvas.querySelectorAll(selector)];
                const size=el=>parseFloat(getComputedStyle(el).fontSize)*zoom;
                return labels.length>0&&labels.every(el=>size(el)>=11.99);
            }""",
                arg=label,
            )
            toggle = page.get_by_role("button", name="Key", exact=True)
            if toggle.get_attribute("aria-expanded") == "true":
                toggle.click()
            canvas.focus()
            canvas.press("?")
            panel = page.get_by_role("region", name="View key", exact=True)
            expect(panel).to_be_visible()
            kind = "flow" if label == "Task graph" else "mapping"
            shoot(page, f"catalog-{kind}-key-{appearance}-{width}")
            if width == 390:
                expect(panel).to_have_css("position", "fixed")
                assert abs(panel.bounding_box()["y"] + panel.bounding_box()["height"] - 1000) <= 1
            else:
                key_box = panel.bounding_box()
                zoom_box = page.get_by_role("button", name="Zoom in", exact=True).bounding_box()
                assert key_box["y"] >= zoom_box["y"] + zoom_box["height"]
            panel.press("Escape")
            expect(panel).not_to_be_visible()
            expect(toggle).to_be_focused()
            collapse = page.get_by_role("button", name="Collapse catalog sidebar", exact=True)
            if collapse.is_visible():
                collapse.click()
            expect(page.get_by_role("tree", name="Catalog objects")).not_to_be_visible()
            page.get_by_role("button", name="Expand catalog sidebar", exact=True).press("Enter")
            expect(page.get_by_role("tree", name="Catalog objects")).to_be_visible()
        assert problems == []
        browser.close()


def test_mapping_ports_and_edges_stay_attached_when_columns_scroll_and_resize(mappings):
    _, url = mappings
    with sync_playwright() as pw:
        browser, page, problems = open_page(
            pw, viewport={"width": 1440, "height": 1000}, show_scrollbars=True
        )
        sign_in(page, url, "/ui/projects/default/catalog/tasks/ORDERS.load?tab=mapping")
        diagram = page.get_by_label("Task mapping diagram", exact=True)
        expect(diagram).to_be_visible()
        page.get_by_role("button", name="Show all columns", exact=True).click()
        source = diagram.locator('[data-id="source:raw.orders"]')
        expect(source.locator("[data-port]")).to_have_count(12)
        attached = """() => {
            const node=document.querySelector('[data-id="source:raw.orders"]');
            const box=node.querySelector('.diagram-node').getBoundingClientRect();
            const handles=[...node.querySelectorAll('.react-flow__handle')];
            return handles.length>=12 && handles.every(handle=>{
                const port=handle.getBoundingClientRect();
                return port.top>=box.top && port.bottom<=box.bottom;
            });
        }"""
        connected = """() => {
            const diagram=document.querySelector('[aria-label="Task mapping diagram"]');
            const ports=[...diagram.querySelectorAll('.react-flow__handle')].map(handle=>{
                const box=handle.getBoundingClientRect();
                return {x:box.x+box.width/2,y:box.y+box.height/2};
            });
            const paths=[...diagram.querySelectorAll('path.react-flow__edge-path')];
            return paths.length>0 && paths.every(path=>[0,path.getTotalLength()].every(length=>{
                const point=path.getPointAtLength(length);
                const screen=new DOMPoint(point.x,point.y).matrixTransform(path.getScreenCTM());
                return ports.some(port=>Math.hypot(port.x-screen.x,port.y-screen.y)<6);
            }));
        }"""
        page.wait_for_function(attached)
        page.wait_for_function(connected)
        scroll = source.locator(".nowheel")
        before = source.locator('[data-handleid="amount"]').bounding_box()
        scroll.evaluate(
            "el => { el.scrollTop=el.scrollHeight; el.dispatchEvent(new Event('scroll')); }"
        )
        page.wait_for_function(attached)
        page.wait_for_function(
            """before => {
            const node=document.querySelector('[data-id="source:raw.orders"]');
            const port=node.querySelector('[data-handleid="amount"]');
            return port.getBoundingClientRect().y < before;
        }""",
            arg=before["y"],
        )
        page.wait_for_function(connected)
        viewport = diagram.locator(".react-flow__viewport").evaluate(
            "el => getComputedStyle(el).transform"
        )
        original = source.locator(".diagram-node").bounding_box()
        resize = source.locator(".react-flow__resize-control.bottom.right.handle")
        start = resize.bounding_box()
        assert start["width"] == 12 and start["height"] == 12
        page.mouse.move(start["x"] + start["width"] / 2, start["y"] + start["height"] / 2)
        page.mouse.down()
        page.mouse.move(start["x"] + 24, start["y"] + 72, steps=8)
        page.mouse.up()
        page.wait_for_function(
            """original => {
            const node=document.querySelector('[data-id="source:raw.orders"] .diagram-node');
            const box=node.getBoundingClientRect();
            return box.width>original.width && box.height>original.height;
        }""",
            arg=original,
        )
        page.wait_for_function(attached)
        page.wait_for_function(connected)
        expect(source.locator("[data-port]")).to_have_count(12)
        assert (
            diagram.locator(".react-flow__viewport").evaluate(
                "el => getComputedStyle(el).transform"
            )
            == viewport
        )
        stationary = diagram.locator('[data-id="source:ref.rates"]')
        untouched = stationary.bounding_box()
        header = source.locator("strong").bounding_box()
        moved = source.bounding_box()
        page.mouse.move(header["x"] + 20, header["y"] + 8)
        page.mouse.down()
        page.mouse.move(header["x"] + 70, header["y"] + 48, steps=8)
        page.mouse.up()
        after = source.bounding_box()
        other = stationary.bounding_box()
        assert 40 <= after["x"] - moved["x"] <= 52
        assert 30 <= after["y"] - moved["y"] <= 42
        assert abs(other["x"] - untouched["x"]) < 2
        assert abs(other["y"] - untouched["y"]) < 2
        page.wait_for_function(connected)
        assert problems == []
        browser.close()


@pytest.mark.parametrize(
    "object_path", ["pipelines/ORDERS", "tasks/ORDERS.load", "tables/mart.orders"]
)
def test_catalog_tabs_own_the_visible_object_panel(mappings, object_path):
    _, url = mappings
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw)
        sign_in(page, url, "/ui/projects/default/catalog/" + object_path)
        active = page.get_by_role("tab", selected=True)
        panel = page.get_by_role("tabpanel")
        expect(panel).to_be_visible()
        expect(active).to_have_attribute("aria-controls", panel.get_attribute("id"))
        expect(panel).to_have_attribute("aria-labelledby", active.get_attribute("id"))
        assert problems == []
        browser.close()


def test_scrolling_the_mapping_key_keeps_its_close_button_visible(mappings):
    _, url = mappings
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1440, "height": 900})
        sign_in(page, url, "/ui/projects/default/catalog/tasks/ORDERS.load?tab=mapping")
        page.get_by_role("button", name="Key", exact=True).click()
        key = page.get_by_role("region", name="View key")
        key.evaluate("el => { el.scrollTop=el.scrollHeight; }")
        assert key.evaluate("el => el.scrollTop") > 0
        close = key.get_by_role("button", name="Close key", exact=True).bounding_box()
        bounds = key.bounding_box()
        assert close["y"] >= bounds["y"]
        assert close["y"] + close["height"] <= bounds["y"] + bounds["height"]
        page.get_by_role("button", name="Close key", exact=True).click()
        expect(key).not_to_be_visible()
        assert problems == []
        browser.close()


@pytest.mark.parametrize(
    ("path", "label"),
    [
        ("tasks/ORDERS.load?tab=mapping", "Task mapping diagram"),
        ("pipelines/ORDERS?tab=lineage", "Task graph"),
    ],
)
def test_catalog_diagrams_use_the_visible_desktop_height_and_fit_all_nodes(mappings, path, label):
    _, url = mappings
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1440, "height": 900})
        sign_in(page, url, "/ui/projects/default/catalog/" + path)
        diagram = page.get_by_label(label, exact=True)
        expect(diagram).to_be_visible()
        before = diagram.bounding_box()
        assert before["y"] + before["height"] <= 880
        page.set_viewport_size({"width": 1440, "height": 700})
        page.wait_for_function(
            """({label,before}) => {
            const diagram=document.querySelector(`[aria-label="${label}"]`);
            const box=diagram.getBoundingClientRect();
            return box.height < before && box.bottom <= innerHeight-20;
        }""",
            arg={"label": label, "before": before["height"]},
        )
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 900})
            expect(diagram.locator(".react-flow__node").first).to_be_visible()
            page.get_by_role("button", name="Fit view", exact=True).click()
            page.wait_for_function(
                """label => {
                const diagram=document.querySelector(`[aria-label="${label}"] .react-flow`);
                const frame=diagram.getBoundingClientRect();
                return [...diagram.querySelectorAll('.react-flow__node')].every(node=>{
                    const box=node.getBoundingClientRect();
                    return box.left>=frame.left && box.right<=frame.right &&
                        box.top>=frame.top && box.bottom<=frame.bottom;
                });
            }""",
                arg=label,
            )
        assert problems == []
        browser.close()


def test_table_lineage_expands_columns_and_highlights_the_recorded_path(mappings):
    _, url = mappings
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1440, "height": 900})
        sign_in(page, url, "/ui/projects/default/catalog/tables/mart.orders?tab=lineage")
        expect(page.get_by_role("tab", name="Lineage diagram", exact=True)).to_be_visible()
        expect(page.get_by_role("tab", name="Column sources", exact=True)).to_be_visible()
        diagram = page.get_by_role("group", name="Lineage diagram", exact=True)
        expect(diagram).to_be_visible()
        expect(diagram.locator("[data-port]")).to_have_count(0)
        page.get_by_role("button", name="Expand all", exact=True).click()
        source = diagram.locator('[data-id="raw.orders"] [data-port="amount"] button')
        target = diagram.locator('[data-id="mart.orders"] [data-port="amount"] button')
        expect(source).to_be_visible()
        expect(target).to_be_visible()
        page.get_by_role("button", name="Fit view", exact=True).click()
        source.click()
        expect(target).to_have_class(re.compile("ring-2"))
        expect(diagram.locator('[data-testid="rf__edge-column:0"]')).to_be_attached()
        page.get_by_role("button", name="Fit view", exact=True).click()
        page.wait_for_function("""() => {
            const canvas=document.querySelector('[aria-label="Lineage diagram"] .react-flow');
            const box=canvas.getBoundingClientRect();
            return [...canvas.querySelectorAll('.react-flow__node')].every(node=>{
                const n=node.getBoundingClientRect();
                return n.left>=box.left && n.right<=box.right &&
                    n.top>=box.top && n.bottom<=box.bottom;
            });
        }""")
        page.get_by_role("button", name="Collapse all", exact=True).click()
        expect(diagram.locator("[data-port]")).to_have_count(0)
        assert problems == []
        browser.close()


def test_column_sources_filters_by_the_selected_writing_task(mappings):
    from etl_craft.services.catalog.collect import build_catalog
    from etl_craft.services.catalog.site import write_site
    from etl_craft.services.operations.documents import docs_folder

    ctx, url = mappings
    with acting_as(ctx.actor), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, "REPAIR")
        add_task(
            conn,
            pipeline,
            "load_backup",
            SQL_ACTION="APPEND_TABLE",
            TARGET_OBJECT="mart.orders",
            SELECT_QUERY="SELECT id, amount FROM raw.orders",
        )
    with acting_as(ctx.actor):
        write_site(build_catalog(ctx.engine, ctx.config), ctx.config, docs_folder(ctx.config))
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1440, "height": 900})
        sign_in(page, url, "/ui/projects/default/catalog/tables/mart.orders?tab=columns")
        writer = page.get_by_label("Writing task")
        writer.select_option("ORDERS.load")
        expect(page.get_by_role("table", name="Column sources")).to_contain_text("ORDERS.load")
        writer.select_option("REPAIR.load_backup")
        expect(page.get_by_role("table", name="Column sources")).to_contain_text(
            "REPAIR.load_backup"
        )
        expect(page.get_by_role("table", name="Column sources")).not_to_contain_text("ORDERS.load")
        writer.select_option("")
        expect(page.get_by_role("table", name="Column sources")).to_be_visible()
        assert problems == []
        browser.close()


def test_node_header_double_click_and_keyboard_menu_follow_navigation_rule(mappings):
    _, url = mappings
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1440, "height": 900})
        sign_in(page, url, "/ui/projects/default/catalog/tables/mart.orders?tab=lineage")
        node = page.locator('[data-id="raw.orders"]')
        header = node.get_by_role("button", name="Expand raw.orders", exact=True)
        header.click()
        header = node.get_by_role("button", name="Collapse raw.orders", exact=True)
        expect(header).to_have_attribute("aria-expanded", "true")
        header.evaluate("""element => {
            window.expansionChanges = [];
            new MutationObserver(records => records.forEach(record =>
                window.expansionChanges.push(record.target.getAttribute('aria-expanded'))))
                .observe(element, {attributes:true, attributeFilter:['aria-expanded']});
        }""")
        with page.expect_popup() as opened:
            header.dblclick()
        popup = opened.value
        expect(popup).to_have_url(re.compile(r"/ui/projects/default/catalog/tables/raw\.orders$"))
        expect(popup.get_by_role("heading", name="orders", exact=True)).to_be_visible()
        expect(header).to_have_attribute("aria-expanded", "true")
        assert popup.evaluate("window.opener === null")
        assert page.evaluate("window.expansionChanges") == []
        popup.close()
        menu = node.get_by_role("button", name="Node actions for raw.orders", exact=True)
        menu.focus()
        page.keyboard.press("Enter")
        item = page.get_by_role("menuitem", name="Open catalog details", exact=True)
        expect(item).to_be_focused()
        page.keyboard.press("ArrowDown")
        expect(page.get_by_role("menuitem", name="Collapse", exact=True)).to_be_focused()
        page.keyboard.press("Escape")
        expect(item).not_to_be_visible()
        expect(menu).to_be_focused()
        page.keyboard.press("Enter")
        expect(item).to_be_focused()
        page.keyboard.press("Enter")
        expect(page).to_have_url(re.compile(r"/ui/projects/default/catalog/tables/raw\.orders$"))
        expect(page.get_by_role("heading", name="orders", exact=True)).to_be_visible()
        assert problems == []
        browser.close()


@pytest.fixture
def join_flow(site):
    """One task joins three tables, filtering two of them first and the joined rows after."""
    from etl_craft.services.catalog.collect import build_catalog
    from etl_craft.services.catalog.site import write_site
    from etl_craft.services.operations.documents import docs_folder
    from fixtures.metadata import add_source_column

    ctx, url = site
    with acting_as(ctx.actor), ctx.engine.begin() as conn:
        for table, names in [
            ("cdc.calls", ["id", "agent_id", "area_id", "client"]),
            ("ds.agents", ["id", "active"]),
            ("ds.areas", ["id", "name"]),
        ]:
            for position, name in enumerate(names, 1):
                add_source_column(conn, table, name, "VARCHAR", position)
        pipeline = add_pipeline(conn, "CALLS")
        add_task(
            conn,
            pipeline,
            "enrich",
            SQL_ACTION="OVERWRITE_TABLE",
            TARGET_OBJECT="ods.calls",
            SELECT_QUERY=(
                "SELECT c.id, a.id AS agent, s.name AS area FROM cdc.calls c "
                "JOIN ds.agents a ON a.id = c.agent_id "
                "LEFT JOIN ds.areas s ON s.id = c.area_id "
                "WHERE c.client = 'ALPHA' AND a.active = 'Y' AND a.id <> c.id"
            ),
        )
        from fixtures.metadata import add_table, insert

        check = add_task(conn, pipeline, "check", "BUSINESS_RULES")
        insert(
            conn,
            "INSERT INTO CFG_BUSINESS_RULES (BUSINESS_RULE_NAME, PIPELINE_ID, TASK_ID, "
            "BUSINESS_RULE_SQL, BUSINESS_RULE_TYPE, BUSINESS_RULE_KEY_COLUMN, TARGET_TABLE_ID, "
            "SEQUENCE_NUMBER, BUSINESS_RULE_LEVEL) VALUES "
            "(:name, :p, :t, :rule_sql, 'REJECT', 'id', :target, 1, 'ROW')",
            "BUSINESS_RULE_ID",
            name="area_named",
            p=pipeline,
            t=check,
            rule_sql="SELECT t.id FROM $$rows_in_scope t WHERE t.area IS NULL",
            target=add_table(conn, "ods.calls"),
        )
    with acting_as(ctx.actor):
        write_site(build_catalog(ctx.engine, ctx.config), ctx.config, docs_folder(ctx.config))
    return ctx, url


@pytest.mark.parametrize("appearance,width", [("light", 1280), ("dark", 1280), ("light", 390)])
def test_mapping_draws_the_select_as_a_flow_with_two_input_joins(join_flow, appearance, width):
    _, url = join_flow
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": width, "height": 1000})
        page.emulate_media(color_scheme=appearance)
        sign_in(page, url, "/ui/projects/default/catalog/tasks/CALLS.enrich?tab=mapping")
        diagram = page.get_by_label("Task mapping diagram", exact=True)
        expect(diagram.locator('[data-id="source:ds.areas"]')).to_be_visible()
        boxes = page.evaluate("""() => Object.fromEntries([...document.querySelectorAll(
            '[aria-label="Task mapping diagram"] .react-flow__node')].map(node=>{
            const box=node.getBoundingClientRect();
            return [node.dataset.id,{x:box.x,y:box.y,title:node.innerText.split('\\n')[0]}];}))""")
        joins = sorted(
            (b for b in boxes.values() if "join" in b["title"].lower()), key=lambda b: b["x"]
        )
        # Each join names its kind and the table it brings in.
        assert [j["title"] for j in joins] == ["Join ds.agents", "Left join ds.areas"]
        filters = sorted(
            (b for b in boxes.values() if b["title"] == "Filter"), key=lambda b: b["x"]
        )
        tables = {name: boxes[f"source:{name}"] for name in ("cdc.calls", "ds.agents", "ds.areas")}
        # Each join takes the next column, its header centred on the tables it has read: the
        # first midway between calls and agents, the second level with the middle of all three.
        assert len(joins) == 2 and joins[0]["x"] < joins[1]["x"]
        calls, agents = tables["cdc.calls"]["y"], tables["ds.agents"]["y"]
        assert abs(joins[0]["y"] - (calls + agents) / 2) < 1
        assert abs(joins[1]["y"] - agents) < 1
        # Calls and agents are filtered before the join; the cross-table filter runs after both.
        assert len(filters) == 3
        assert all(f["x"] < joins[0]["x"] for f in filters[:2])
        assert filters[2]["x"] > joins[0]["x"]
        rows = page.evaluate("""() => [...document.querySelectorAll(
            '[aria-label="Task mapping diagram"] .react-flow__edge')]
            .map(edge=>edge.getAttribute('aria-label')||'')""")
        into = "Highlight path: ds.areas.id → Left join ds.areas"
        assert any(row.startswith(into) for row in rows), rows
        shoot(page, f"mapping-join-flow-{appearance}-{width}")
        assert not problems
        browser.close()


def test_rules_show_only_in_the_task_that_runs_them(join_flow):
    _, url = join_flow
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1280, "height": 1000})
        # enrich writes ods.calls, which CALLS.check checks: enrich runs no rule.
        sign_in(page, url, "/ui/projects/default/catalog/tasks/CALLS.enrich?tab=mapping")
        diagram = page.get_by_label("Task mapping diagram", exact=True)
        expect(diagram.locator('[data-id="target:ods.calls"]')).to_be_visible()
        expect(diagram.locator('[data-id="rules"]')).to_have_count(0)
        page.goto(url + "/ui/projects/default/catalog/tasks/CALLS.check?tab=mapping")
        expect(diagram.locator('[data-id="source:ods.calls"]')).to_be_visible()
        rules = diagram.locator('[data-id="rules"]')
        expect(rules).to_contain_text("area_named")
        expect(rules).to_contain_text("REJECT · ROW")
        expect(diagram.locator('[data-id="source:ods.calls"]')).to_contain_text("area")
        shoot(page, "mapping-rules-task-light-1280")
        assert not problems
        browser.close()
