"""Run ``run --rerun`` as a local deployment without a controller does: prepare, then resume."""

from dataclasses import replace

from etl_craft.engine import runlog
from etl_craft.execution.attempt_types import ChildOptions
from etl_craft.execution.pipeline import run_pipeline
from etl_craft.execution.reruns import prepare_rerun


def rerun_task(
    engine,
    config,
    pipeline_code,
    task_code,
    reason,
    *,
    with_downstream=False,
    child=None,
    hooks=None,
    selector=runlog.ACTIVE_RUN,
):
    prepared = prepare_rerun(
        engine,
        config,
        pipeline_code,
        task_code,
        reason,
        with_downstream=with_downstream,
        selector=selector,
    )
    ran = run_pipeline(
        engine,
        config,
        pipeline_code,
        child=child or ChildOptions(),
        hooks=hooks,
        selector=runlog.RunSelector(run_id=prepared.pipeline_run_id),
    )
    return replace(ran, message=f"{prepared.message}. {ran.message}")
