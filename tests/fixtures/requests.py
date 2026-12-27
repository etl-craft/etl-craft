"""Serve test calls inside a recorded request, as the CLI and API serve every action."""

import json
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.engine.audit import command_request, register_engine


@contextmanager
def recorded_request(engine: Engine, command: str) -> Iterator[None]:
    """Record ``command`` in ``engine``'s AUD_ACTIONS for the duration of the block."""
    with acting_as(SYSTEM_ACTOR), command_request(command, {}, project_id=1):
        register_engine(engine)
        yield


def refused_runs(conn: Connection) -> list[tuple[int | None, int | None, str]]:
    """Return the pipeline, the task and the recorded reason of every refused ``run``."""
    rows = conn.execute(
        text(
            "SELECT PIPELINE_ID AS pipeline, TASK_ID AS task, ARGUMENTS AS arguments "
            "FROM AUD_ACTIONS WHERE COMMAND='run' AND OUTCOME='REFUSED' ORDER BY ACTION_ID"
        )
    ).all()
    given = [json.loads(r.arguments) if isinstance(r.arguments, str) else r.arguments for r in rows]
    return [
        (row.pipeline, row.task, arguments["refusal_reason"])
        for row, arguments in zip(rows, given, strict=True)
    ]
