"""Monitor statement counts stay fixed as schedules and runs grow, and its first page is small."""

import json
from datetime import timedelta

import pytest
from sqlalchemy import event, text

from etl_craft.core.actor import SYSTEM_ACTOR, Actor, ActorKind, acting_as
from etl_craft.core.enums import ApiRole
from etl_craft.core.time import as_utc
from etl_craft.services.operations import OperationContext, to_json
from etl_craft.services.operations.monitor import build
from etl_craft.services.operations.requests import MonitorInput
from fixtures.catalog_scale import SEQUENCE

pytestmark = pytest.mark.usefixtures("selected_default_project")


def seed(conn, prefix, count):
    """Add hourly schedules, each with one active run, and return when they were defined."""
    conn.execute(
        text(
            SEQUENCE
            + """INSERT INTO CFG_PIPELINES
                (PIPELINE_CODE, PIPELINE_NAME, REFRESH_TYPE, RUN_SCHEDULE)
            SELECT :prefix || '_' || CAST(n AS VARCHAR), :prefix || '_' || CAST(n AS VARCHAR),
                   'FULL', '0 * * * *' FROM seq"""
        ),
        {"prefix": prefix, "count": count},
    )
    conn.execute(
        text(
            """INSERT INTO AUD_PIPELINES_RUN_LOG (PIPELINE_ID, STATUS)
            SELECT PIPELINE_ID, 'IN-PROGRESS' FROM CFG_PIPELINES
            WHERE substr(PIPELINE_CODE, 1, length(:prefix) + 1) = :prefix || '_'"""
        ),
        {"prefix": prefix},
    )
    return as_utc(
        conn.execute(
            text("SELECT MAX(UPDATED_DATE) AS at FROM CFG_PIPELINES WHERE PIPELINE_CODE LIKE :p"),
            {"p": prefix + "_%"},
        ).scalar_one()
    )


def test_monitor_reads_a_fixed_number_of_statements_as_schedules_grow(engine_db):
    reader = OperationContext(
        engine_db.engine, engine_db.config, Actor("owner", ActorKind.USER), role=ApiRole.ADMIN
    )
    statements = []
    measured = []
    for prefix, count in (("SMALL", 50), ("LARGE", 500)):
        with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
            defined = seed(conn, prefix, count)
        now = defined.replace(minute=0, second=0, microsecond=0) + timedelta(hours=3, minutes=6)
        statements.clear()
        listener = lambda *_args: statements.append(1)  # noqa: E731
        event.listen(engine_db.engine, "before_cursor_execute", listener)
        try:
            with engine_db.engine.connect() as conn:
                view = build(conn, reader, MonitorInput(), now)
        finally:
            event.remove(engine_db.engine, "before_cursor_execute", listener)
        measured.append(len(statements))
        # Every pipeline missed three hourly starts and has a running run.
        assert view.counts["LATE"] >= count and view.counts["RUNNING"] >= count
        assert len(json.dumps(to_json(view)).encode()) <= 250 * 1024
    assert measured[0] == measured[1], measured
    assert measured[0] <= 4, measured
