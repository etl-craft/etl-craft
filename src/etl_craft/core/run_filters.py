"""``PIPELINE_RUN_ID_FILTER``: which runs' rows a SQL task reads or a business-rules task checks."""

from collections.abc import Mapping

from etl_craft.core.enums import Handler
from etl_craft.core.enums_positions import RunFilter
from etl_craft.core.task_parameter_specs import PIPELINE_RUN_ID_FILTER_SPEC as SPEC
from etl_craft.core.task_parameters import read_enum


def read_run_filter(params: Mapping[str, str], *, task: str, handler: Handler) -> RunFilter:
    """Read the parameter; ``true`` and ``false`` count in any case, like every other switch."""
    raw = params.get(SPEC.name)
    if raw is not None and raw.strip().lower() in {RunFilter.THIS_RUN, RunFilter.NONE}:
        params = {SPEC.name: raw.lower()}
    return read_enum(params, SPEC, RunFilter, task=task, handler=handler)


def rows_of(
    chosen: RunFilter, *, pipeline_id: int, since_run_id: int, run_id: int, alias: str = ""
) -> str:
    """Return the condition on the rows of the runs that ``chosen`` selects.

    ``since_run_id`` is the last complete run before ``run_id``; only the wider choice reads it.
    """
    if chosen == RunFilter.THIS_RUN:
        return f"{alias}ec_pipeline_run_id = {int(run_id)}"
    return (
        f"({alias}ec_pipeline_id = {int(pipeline_id)} AND "
        f"{alias}ec_pipeline_run_id BETWEEN {int(since_run_id) + 1} AND {int(run_id)})"
    )


def reads_since(params: Mapping[str, str]) -> bool:
    """Whether the task also reads the rows of the failed runs since the last successful one."""
    return (params.get(SPEC.name) or "").strip() == RunFilter.SINCE_LAST_SUCCESS
