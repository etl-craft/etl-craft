"""A catalog table page: the contract's documentation and the warehouse's live definition."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from test_react_ui import open_page, sign_in

from etl_craft.core.actor import acting_as
from etl_craft.warehouse.connection import build_warehouse_engine
from fixtures.metadata import add_pipeline, add_source_column, add_task

pytestmark = pytest.mark.browser


@pytest.fixture
def documented(site):
    from etl_craft.services.catalog.collect import build_catalog
    from etl_craft.services.catalog.site import write_site
    from etl_craft.services.operations.documents import docs_folder

    ctx, url = site
    warehouse = build_warehouse_engine(ctx.config)
    with warehouse.begin() as conn:
        conn.execute(text("CREATE SCHEMA sales"))
        conn.execute(text("CREATE TABLE sales.orders (order_id BIGINT, amount DECIMAL(12,2))"))
        # A change made by hand after the contract created the table.
        conn.execute(text("ALTER TABLE sales.orders ADD COLUMN added_by_hand VARCHAR"))
        conn.execute(text("COMMENT ON COLUMN sales.orders.amount IS 'Set by hand, in cents'"))
    warehouse.dispose()
    with acting_as(ctx.actor), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, "ORDERS")
        add_source_column(conn, "sales.orders", "order_id", "BIGINT", 1)
        add_source_column(conn, "sales.orders", "amount", "DECIMAL(12,2)", 2)
        conn.execute(
            text("UPDATE CFG_TABLES SET DOCUMENTATION=:prose WHERE TABLE_NAME='orders'"),
            {"prose": "One row per customer order.\nLoaded nightly from the shop feed."},
        )
        conn.execute(
            text("UPDATE CFG_COLUMNS SET DOCUMENTATION='Order key' WHERE COLUMN_NAME='order_id'")
        )
        add_task(
            conn,
            pipeline,
            "report",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT="sales.order_totals",
            SELECT_QUERY="SELECT order_id, amount FROM sales.orders",
        )
    with acting_as(ctx.actor):
        from dataclasses import replace

        shown = replace(
            ctx.config, docs_site=replace(ctx.config.docs_site, show_code=True, show_ddl=True)
        )
        catalog = build_catalog(ctx.engine, shown, with_warehouse=True)
        write_site(catalog, ctx.config, docs_folder(ctx.config))
    return url


GRANTS = [
    "GRANT OWNERSHIP ON TABLE triage.sales.orders TO ROLE LOADER;",
    "GRANT SELECT ON TABLE triage.sales.orders TO ROLE ANALYST;",
]


def with_grants(page):
    """Serve the built catalog with grants on sales.orders, as Snowflake would list them."""

    def handle(route):
        if "catalog.json" not in route.request.url:
            route.continue_()
            return
        response = route.fetch()
        document = response.json()
        for table in document["tables"]:
            if table["name"] == "sales.orders":
                table["grants"], table["grants_problem"] = GRANTS, None
        route.fulfill(response=response, json=document)

    page.route("**/catalog/page*", handle)


def shoot(page, name):
    shots = os.environ.get("ETL_CRAFT_UI_SCREENSHOTS")
    if shots:
        Path(shots).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=f"{shots}/{name}.png", full_page=True)


@pytest.mark.parametrize("site", ["statistics"], indirect=True)
@pytest.mark.parametrize("scheme,width", [("light", 1440), ("dark", 1440), ("light", 390)])
def test_table_page_shows_contract_documentation_and_the_live_definition(documented, scheme, width):
    url = documented
    with sync_playwright() as pw:
        browser, page, problems = open_page(
            pw, color_scheme=scheme, viewport={"width": width, "height": 1000}
        )
        sign_in(page, url, "/ui/projects/default/catalog/tables/sales.orders")
        expect(page.get_by_text("One row per customer order.", exact=False)).to_be_visible()
        columns = page.get_by_role("table", name="Columns", exact=True)
        expect(columns).to_contain_text("Order key")
        expect(columns).to_contain_text("Set by hand, in cents (warehouse comment)")
        shoot(page, f"table-documentation-{scheme}-{width}")
        page.get_by_role("tab", name="Definition", exact=True).click()
        expect(page.get_by_role("tab", name="Definition", exact=True)).to_have_attribute(
            "aria-selected", "true"
        )
        expect(page.get_by_role("tab", name="Overview", exact=True)).to_have_attribute(
            "aria-selected", "false"
        )
        definition = page.get_by_label("Live definition of sales.orders", exact=True)
        expect(definition).to_contain_text("added_by_hand")
        expect(definition).to_contain_text("COMMENT ON COLUMN")
        expect(page.get_by_text("This warehouse has no table grants.", exact=False)).to_be_visible()
        page.context.grant_permissions(["clipboard-read", "clipboard-write"])
        page.get_by_role("button", name="Copy the live definition", exact=True).click()
        expect(page.get_by_text("Definition copied.")).to_be_visible()
        assert "added_by_hand" in page.evaluate("navigator.clipboard.readText()")
        shoot(page, f"table-definition-{scheme}-{width}")
        with_grants(page)
        page.goto(f"{url}/ui/projects/default/catalog/tables/sales.orders?tab=definition")
        expect(definition).to_contain_text(
            "GRANT SELECT ON TABLE triage.sales.orders TO ROLE ANALYST;"
        )
        page.get_by_role("button", name="Copy the live definition and grants", exact=True).click()
        assert "TO ROLE ANALYST" in page.evaluate("navigator.clipboard.readText()")
        shoot(page, f"table-definition-grants-{scheme}-{width}")
        page.unroute("**/catalog/page*")
        page.goto(f"{url}/ui/projects/default/catalog/tables/sales.order_totals?tab=definition")
        expect(
            page.get_by_text("sales.order_totals is not deployed in the warehouse")
        ).to_be_visible()
        shoot(page, f"table-definition-missing-{scheme}-{width}")
        assert not [p for p in problems if "status of 404" not in p]
        browser.close()
