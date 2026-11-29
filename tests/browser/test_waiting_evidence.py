"""A task that has not started shows its recorded blocker in the task panel."""

import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from test_react_ui import open_page, shoot, sign_in

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.engine import transitions
from fixtures.metadata import add_pipeline, add_task, start_run

pytestmark = pytest.mark.browser

REASON = "pool heavy: needs 2048 MB and 1 CPU; no active agent has 2048 MB free"


@pytest.mark.parametrize(
    "scheme,width", [("light", 1440), ("dark", 1440), ("light", 390), ("dark", 390)]
)
def test_a_queued_task_shows_its_placement_reason_and_since_when(site, scheme, width):
    ctx, url = site
    with acting_as(SYSTEM_ACTOR), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, "WAITS")
        task = add_task(conn, pipeline, "LOAD")
        run = start_run(conn, pipeline)
        summary = transitions.find_or_create_task_run(conn, task, run).task_run_id
        attempt = transitions.queue_attempt(conn, summary, SYSTEM_ACTOR)
        conn.execute(
            text("UPDATE AUD_TASK_ATTEMPTS SET ERROR_MESSAGE=:reason WHERE ATTEMPT_ID=:attempt"),
            {"reason": REASON, "attempt": attempt},
        )
    with sync_playwright() as pw:
        browser, page, problems = open_page(
            pw, color_scheme=scheme, viewport={"width": width, "height": 900}
        )
        sign_in(page, url, f"/ui/projects/default/pipelines/WAITS?run={run}&task=LOAD")
        waiting = page.get_by_role("region", name="Waiting", exact=True)
        expect(waiting).to_contain_text("Queued")
        expect(waiting).to_contain_text("Placement")
        expect(waiting.get_by_text(REASON, exact=True)).to_have_count(1)
        expect(waiting).to_contain_text("Since")
        expect(page.get_by_text("Try 1 has not started, so it has no log yet.")).to_be_visible()
        waiting.evaluate("(node) => node.scrollIntoView({block: 'center'})")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        shoot(page, f"waiting-{scheme}-{width}")
        assert not problems
        browser.close()
