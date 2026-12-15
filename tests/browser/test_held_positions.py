"""A failed COMMIT_POSITIONS=RUN run's page says its positions were not committed."""

import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from test_react_platform import shoot
from test_react_ui import open_page, sign_in

from etl_craft.core.actor import Actor, acting_as
from etl_craft.core.enums import ActorKind, RunStatus
from etl_craft.engine import transitions as tr
from etl_craft.engine.repository.events import record_event
from etl_craft.engine.repository.offsets import StoredOffset
from fixtures.metadata import add_pipeline, add_task, finish_run, start_run

pytestmark = pytest.mark.browser


@pytest.fixture
def failed(site):
    ctx, url = site
    with acting_as(Actor("owner", ActorKind.USER)), ctx.engine.begin() as conn:
        pipeline = add_pipeline(conn, "GAMMA")
        land = add_task(conn, pipeline, "LAND", "PYTHON")
        objects = add_task(conn, pipeline, "OBJECTS", "EVENT_WAIT")
        conn.execute(
            text("UPDATE CFG_PIPELINES SET COMMIT_POSITIONS='RUN' WHERE PIPELINE_ID=:id"),
            {"id": pipeline},
        )
        run = start_run(conn, pipeline)
        landed = tr.find_or_create_task_run(conn, land, run).task_run_id
        tr.finish_task_run(
            conn, landed, status=RunStatus.SUCCESS, offset=StoredOffset("NUMBER", "5211")
        )
        waited = tr.find_or_create_task_run(conn, objects, run).task_run_id
        key = "gamma/2026-12-14/batch-0998.json"
        record_event(conn, objects, waited, {"keys": [key], "files": [{"path": f"s3://{key}"}]})
        tr.finish_task_run(conn, waited, status=RunStatus.SUCCESS)
        finish_run(conn, run, RunStatus.FAILED)
    return url, run


@pytest.mark.parametrize("width", [1440, 390])
@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_failed_run_names_its_uncommitted_positions(failed, scheme, width):
    url, run = failed
    with sync_playwright() as pw:
        browser, page, problems = open_page(
            pw, color_scheme=scheme, viewport={"width": width, "height": 1000}
        )
        sign_in(page, url, f"/ui/projects/default/runs/GAMMA/{run}")
        panel = page.get_by_role("region", name="Held source positions")
        expect(panel.get_by_role("heading")).to_have_text("Source positions not committed")
        expect(panel).to_contain_text("the next run reads the same range again")
        expect(panel.get_by_text("Offset (NUMBER)")).to_be_visible()
        expect(panel.get_by_text("s3://gamma/2026-12-14/batch-0998.json")).to_be_visible()
        panel.scroll_into_view_if_needed()
        shoot(page, f"held-positions-{scheme}-{width}")
        assert problems == []
        browser.close()
