"""Where a task with ``PIPELINE_RUN_ID_FILTER=SINCE_LAST_SUCCESS`` starts to read."""

import logging
import sys
from collections.abc import Iterable

from sqlalchemy import bindparam
from sqlalchemy.engine import Connection

from etl_craft.core.errors import EtlCraftError
from etl_craft.core.graph import build_graph
from etl_craft.core.run_filters import reads_since
from etl_craft.core.task_parameter_specs import PIPELINE_RUN_ID_FILTER_SPEC
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.dependencies import fetch_pipeline_graph
from etl_craft.engine.repository.tasks import fetch_tasks_parameters

logger = logging.getLogger(__name__)


def last_complete_run(conn: Connection, pipeline_id: int, task_id: int, run_id: int) -> int:
    """Return the last run before ``run_id`` whose rows the task is done with; 0 when none is.

    A task is done with a run that succeeded with it and with every later task that reads the
    same way. So a run whose rows a later task has yet to read is prepared and checked again
    before that task reads them.
    """
    data = fetch_pipeline_graph(conn, pipeline_id)
    later = build_graph(data.tasks, data.same_pipeline_edges).downstream_of(task_id)
    params = fetch_tasks_parameters(conn, later)
    readers = {task_id, *(task for task in later if reads_since(params[task]))}
    return _newest(conn, pipeline_id, readers, run_id)


def runs_read_on_from(conn: Connection) -> str:
    """Return the runs from which the selected project's tasks would read on now, as ``,12,45,``.

    A task whose last complete run is gone from the history would read all of the pipeline's rows
    again, and an append would write them again. A pipeline whose task graph cannot be read keeps
    the last run in which all of its tasks that read this way succeeded: it is early enough for
    each of them.
    """
    readers: dict[int, set[int]] = {}
    for row in conn.execute(statement(conn, "run_filter_tasks")):
        if reads_since({PIPELINE_RUN_ID_FILTER_SPEC.name: row.value}):
            readers.setdefault(row.pipeline_id, set()).add(row.task_id)
    runs = set()
    for pipeline_id, tasks in readers.items():
        try:
            data = fetch_pipeline_graph(conn, pipeline_id)
            graph = build_graph(data.tasks, data.same_pipeline_edges)
        except EtlCraftError as error:
            logger.info("pipeline_id=%d: its task graph cannot be read: %s", pipeline_id, error)
            runs.add(_newest(conn, pipeline_id, tasks, sys.maxsize))
            continue
        for task_id in tasks:
            later = graph.downstream_of(task_id) & tasks
            runs.add(_newest(conn, pipeline_id, {task_id} | later, sys.maxsize))
    return "".join(f",{run}" for run in sorted(runs)) + ","


def _newest(conn: Connection, pipeline_id: int, tasks: Iterable[int], run_id: int) -> int:
    """Return the newest complete run before ``run_id`` in which all of ``tasks`` succeeded."""
    task_ids = sorted(tasks)
    query = statement(conn, "last_complete_run").bindparams(bindparam("task_ids", expanding=True))
    found = conn.execute(
        query,
        {
            "pipeline_id": pipeline_id,
            "run_id": run_id,
            "task_ids": task_ids,
            "tasks": len(task_ids),
        },
    ).scalar_one_or_none()
    return found or 0
