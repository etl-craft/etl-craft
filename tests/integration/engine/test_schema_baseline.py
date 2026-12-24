"""The 0.9.0 baseline enforces the columns the alpha migrations had to leave loose."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from fixtures.metadata import add_pipeline

pytestmark = pytest.mark.usefixtures("selected_default_project")


@pytest.mark.parametrize("value", [None, "BOTH"])
def test_commit_positions_is_required_and_checked(engine_db, value):
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
    with (
        pytest.raises(IntegrityError),
        acting_as(SYSTEM_ACTOR),
        engine_db.engine.begin() as conn,
    ):
        conn.execute(
            text("UPDATE CFG_PIPELINES SET COMMIT_POSITIONS=:value WHERE PIPELINE_ID=:id"),
            {"value": value, "id": pipeline},
        )


def test_a_new_pipeline_commits_positions_per_task(engine_db):
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        mode = conn.execute(
            text("SELECT COMMIT_POSITIONS AS mode FROM CFG_PIPELINES WHERE PIPELINE_ID=:id"),
            {"id": pipeline},
        ).scalar_one()
    assert mode == "TASK"


@pytest.mark.parametrize("value", [None, "ALL"])
def test_published_part_is_required_and_checked(engine_db, value):
    with (
        pytest.raises(IntegrityError),
        acting_as(SYSTEM_ACTOR),
        engine_db.engine.begin() as conn,
    ):
        conn.execute(
            text(
                "INSERT INTO AUD_PROJECT_BUNDLES (BUNDLE_ID, MANIFEST, CREATED_BY, CREATED_AT, "
                "PUBLISHED_PART) VALUES (:id, '{}', 'system', :now, :part)"
            ),
            {"id": "a" * 64, "now": datetime.now(UTC), "part": value},
        )


def test_the_baseline_has_no_alpha_only_table_or_column(engine_db):
    with engine_db.engine.connect() as conn:
        catalog = inspect(conn)
        tables = {name.upper(): name for name in catalog.get_table_names()}

        def columns(table):
            return {c["name"].upper(): c for c in catalog.get_columns(tables[table])}

        clone_state, attempts = columns("AUD_CLONE_STATE"), columns("AUD_TASK_ATTEMPTS")
    assert "AUD_ALERT_DELIVERIES" not in tables
    assert "AUD_ALERT_EVENT_DELIVERIES" in tables
    assert "BASELINE_VERSION" not in clone_state
    assert attempts["FAILURE_CLASS"]["nullable"]
    assert attempts["FAILURE_CLASS"]["default"] is None
