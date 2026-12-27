"""Focused mirror fixtures and independently read source rows."""

from dataclasses import replace
from datetime import UTC, datetime

from sqlalchemy import text

from etl_craft.config import CloningConfig
from etl_craft.core.enums import CloningScope


def configured(world, *tables):
    """Copy ``tables``, or every audit table."""
    scope = CloningScope.ALL if tables else CloningScope.AUD
    return replace(world.config, cloning=CloningConfig(enabled=True, scope=scope, tables=tables))


def insert_pause(conn, pipeline, reason, *, closed=True):
    now = datetime.now(UTC)
    return conn.execute(
        text(
            "INSERT INTO AUD_PIPELINE_PAUSES "
            "(PIPELINE_ID,REASON,PAUSED_BY,PAUSED_BY_KIND,PAUSED_AT,RESUMED_AT,ACTIVE_RUNS) "
            "VALUES (:p,:r,'tester','SYSTEM',:now,:resumed,'FINISH') "
            "RETURNING PIPELINE_PAUSE_ID AS pause_id"
        ),
        {"p": pipeline, "r": reason, "now": now, "resumed": now if closed else None},
    ).scalar_one()
