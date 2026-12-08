"""Lists with the selected record below them, kept in the address."""

import json

import pytest
from playwright.sync_api import expect, sync_playwright
from test_react_ui import open_page, shoot, sign_in

from etl_craft.core.enums import ActionName
from fixtures.actions import act

pytestmark = pytest.mark.browser

AGENT = {
    "agent_id": 7,
    "pool": "etl",
    "host": "agent-host",
    "version": "0.9.0a1",
    "status": "ACTIVE",
    "heartbeat_at": "2026-11-29T00:00:00Z",
    "attempts": [41, 42],
    "free_cpu": 2.5,
    "free_memory_mb": 1024,
    "pending_commands": [{"command": "DRAIN"}],
    "used": {"python": 0, "warehouse": 2},
    "free": {"python": 2, "warehouse": 0},
    "running": [
        {
            "attempt_id": 41,
            "status": "RUNNING",
            "slot_kind": "warehouse",
            "started_at": "2026-11-29T00:00:00Z",
            "pid": 4242,
            "project_code": "default",
            "pipeline_code": "ORDERS",
            "pipeline_run_id": 42,
            "task_code": "LOAD",
            "attempt_number": 2,
            "sampled": True,
            "rss_bytes": 220 * 1024 * 1024,
            "cpu_cores": 0.5,
        },
        {
            "attempt_id": 42,
            "status": "CLAIMED",
            "slot_kind": "warehouse",
            "started_at": None,
            "pid": None,
            "project_code": None,
            "pipeline_code": None,
            "pipeline_run_id": None,
            "task_code": None,
            "attempt_number": None,
            "sampled": True,
            "rss_bytes": None,
            "cpu_cores": None,
        },
    ],
}


@pytest.mark.parametrize("width", [1440, 390])
def test_a_selected_group_lists_its_members_below_the_groups(site, width):
    ctx, url = site
    act(ctx, ActionName.GROUP_ADD, name="loaders", description="Nightly load operators")
    act(ctx, ActionName.GROUP_ADD_MEMBER, name="loaders", account="alice")
    act(ctx, ActionName.GROUP_ADD_MEMBER, name="loaders", account="owner")
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": width, "height": 900})
        sign_in(page, url, "/ui/admin?tab=groups")
        table = page.get_by_role("table", name="Groups", exact=True)
        row = table.get_by_role("row").filter(has_text="loaders")
        # The table counts members; the selected group lists them with their controls.
        expect(row).to_contain_text("2")
        expect(row.get_by_role("button", name="Remove")).to_have_count(0)
        row.get_by_role("button", name="loaders", exact=True).click()
        details = page.get_by_role("region", name="Group loaders")
        expect(details).to_contain_text("Nightly load operators")
        expect(details.get_by_role("heading", name="Members · 2")).to_be_visible()
        expect(row).to_have_attribute("aria-current", "true")
        page.reload()
        details.get_by_role("button", name="Remove", exact=True).first.click()
        page.get_by_role("dialog").get_by_role("button", name="Remove", exact=True).click()
        expect(details.get_by_role("heading", name="Members · 1")).to_be_visible()
        details.get_by_role("button", name="Close Group loaders").click()
        expect(details).to_have_count(0)
        page.goto(url + "/ui/admin?tab=groups&group=retired")
        expect(page.get_by_text("Group retired does not exist.")).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not problems
        browser.close()


def test_a_selected_agent_shows_its_work_below_the_agents(site):
    _, url = site
    with sync_playwright() as pw:
        browser, page, problems = open_page(pw, viewport={"width": 1440, "height": 900})
        body = json.dumps({"agents": [AGENT], "pools": [], "deployment": "CONTROLLER_AGENTS"})
        page.route(
            "**/api/v1/agents",
            lambda route: route.fulfill(status=200, content_type="application/json", body=body),
        )
        sign_in(page, url, "/ui/agents?agent=7")
        details = page.get_by_role("region", name="Agent 7")
        expect(details).to_contain_text("agent-host")
        expect(details.get_by_role("heading", name="Running attempts · 2")).to_be_visible()
        expect(details.get_by_role("link", name="ORDERS #42 · LOAD · try 2")).to_have_attribute(
            "href", "/ui/projects/default/runs/ORDERS/42/tasks/LOAD/attempts/41"
        )
        expect(details).to_contain_text("220 MiB · 0.50 CPU · sampled")
        expect(details).to_contain_text("in a pipeline you cannot view")
        expect(details).to_contain_text("No sample yet")
        shoot(page, "agent-selected-1440")
        expect(details.get_by_role("heading", name="Pending commands · 1")).to_be_visible()
        row = page.get_by_role("table", name="Agents").get_by_role("row").filter(has_text="etl")
        expect(row).to_have_attribute("aria-current", "true")
        details.get_by_role("button", name="Close Agent 7").click()
        expect(details).to_have_count(0)
        assert "agent=" not in page.url
        assert not problems
        browser.close()
