"""Monitor across projects, its schedule evidence and the Home strip, at both widths and themes."""

from datetime import UTC, datetime, timedelta

import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from test_react_ui import open_page, shoot, sign_in

from etl_craft.core.actor import Actor, ActorKind, acting_as
from etl_craft.core.enums import ActionName, ApiRole, RunStatus, TriggerKind
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.engine.run_creation import RunCreation, create
from etl_craft.engine.schedule_ticks import schedule_key
from etl_craft.services.operations import OperationContext
from fixtures.actions import act
from fixtures.metadata import add_pipeline, finish_run, start_run

pytestmark = pytest.mark.browser
OWNER = Actor("owner", ActorKind.USER)


@pytest.fixture
def monitored(site):
    ctx, url = site
    admin = OperationContext(ctx.engine, ctx.config, OWNER, role=ApiRole.ADMIN, project="sales")
    act(admin, ActionName.PROJECT_ADD, project="sales", environment_type="PROD", reason="monitor")
    now = datetime.now(UTC)
    with acting_as(OWNER), ctx.engine.begin() as conn:
        sales = conn.execute(
            text("SELECT PROJECT_ID AS id FROM CFG_PROJECTS WHERE PROJECT_CODE='sales'")
        ).scalar_one()
        failed = start_run(conn, add_pipeline(conn, "ORDERS_LOAD"))
        finish_run(conn, failed, "FAILED")
        running = start_run(conn, add_pipeline(conn, "CUSTOMERS"))
        slow = start_run(conn, add_pipeline(conn, "LEDGER", sla_in_hours=1))
        conn.execute(
            text("UPDATE AUD_PIPELINES_RUN_LOG SET START_DATE=:at WHERE PIPELINE_RUN_ID=:id"),
            {"at": now - timedelta(hours=2), "id": slow},
        )
        nightly = add_pipeline(conn, "NIGHTLY", project_id=sales)
        conn.execute(
            text("UPDATE CFG_PIPELINES SET RUN_SCHEDULE='0 2 * * *' WHERE PIPELINE_ID=:id"),
            {"id": nightly},
        )
        tick = (now - timedelta(days=1)).replace(hour=2, minute=0, second=0, microsecond=0)
        options = RunCreation(
            status=RunStatus.QUEUED, run_key=schedule_key(tick), trigger_kind=TriggerKind.SCHEDULE
        )
        with selected_project(sales):
            late = create(conn, nightly, OWNER, options)
    return url, {"failed": failed, "running": running, "slow": slow, "late": late}


@pytest.mark.parametrize(
    "scheme,width", [("light", 1440), ("dark", 1440), ("light", 390), ("dark", 390)]
)
def test_monitor_spans_projects_and_opens_schedule_evidence(monitored, scheme, width):
    url, runs = monitored
    with sync_playwright() as pw:
        browser, page, problems = open_page(
            pw, color_scheme=scheme, viewport={"width": width, "height": 900}
        )
        sign_in(page, url, "/ui/projects/default")
        strip = page.get_by_role("navigation", name="Needs attention")
        expect(strip.get_by_role("link", name="Failing 1")).to_be_visible()
        expect(strip.get_by_role("link", name="Late 1")).to_be_visible()
        expect(page.get_by_text("Loading the dashboard…")).to_have_count(0)
        shoot(page, f"home-strip-{scheme}-{width}")
        strip.get_by_role("link", name="Failing 1").click()
        table = page.get_by_role("table", name="Monitor")
        expect(page.get_by_role("button", name="Failing · 1")).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(table.get_by_role("link", name=f"#{runs['failed']}", exact=True)).to_be_visible()
        expect(table.get_by_role("row").filter(has_text="CUSTOMERS")).to_have_count(0)
        page.get_by_role("button", name="All", exact=True).click()
        expect(table.get_by_role("row").filter(has_text="LEDGER")).to_contain_text(
            "Running past its SLA"
        )
        expect(table.get_by_role("row").filter(has_text="CUSTOMERS")).to_contain_text("Running")
        expect(table.get_by_role("row").filter(has_text="NIGHTLY")).to_have_count(0)
        page.get_by_role("button", name="All projects", exact=True).click()
        row = table.get_by_role("row").filter(has_text="NIGHTLY")
        expect(row).to_contain_text("Queued late")
        expect(row).to_contain_text("PRODUCTION")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        shoot(page, f"monitor-{scheme}-{width}")
        row.get_by_role("button", name=f"Show NIGHTLY run #{runs['late']}").click()
        details = page.get_by_role("region", name=f"NIGHTLY run #{runs['late']}")
        evidence = details.get_by_role("region", name="Next occurrences")
        expect(evidence).to_contain_text("0 2 * * *")
        expect(evidence.get_by_role("listitem")).to_have_count(10)
        expect(details.get_by_role("link", name="Open run")).to_be_visible()
        details.evaluate("(node) => node.scrollIntoView({block: 'start'})")
        assert "row=" in page.url and "scope=all" in page.url
        shoot(page, f"monitor-evidence-{scheme}-{width}")
        assert not problems
        browser.close()
