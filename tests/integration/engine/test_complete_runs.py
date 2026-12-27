"""Where a task that reads every run since the last successful one starts to read."""

from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.enums import RunStatus
from etl_craft.engine import standing_pauses
from etl_craft.engine.complete_runs import last_complete_run, runs_read_on_from
from etl_craft.engine.repository.pipelines import selected_project
from fixtures.metadata import (
    add_dependency,
    add_pipeline,
    add_task,
    finish_run,
    pipeline_project_id,
    start_run,
    task_run,
    upstream_run,
)

SINCE = {"PIPELINE_RUN_ID_FILTER": "SINCE_LAST_SUCCESS"}


@pytest.fixture
def chain(engine_db):
    """``land`` -> ``stage`` -> ``publish`` -> ``report``; stage and publish read since then."""
    with acting_as(SYSTEM_ACTOR), engine_db.engine.begin() as conn:
        pipeline = add_pipeline(conn, "SALES")
        with selected_project(pipeline_project_id(conn, pipeline)):
            tasks = {
                code: add_task(conn, pipeline, code, "SQL", SQL_ACTION="APPEND_TABLE", **params)
                for code, params in (("land", {}), ("stage", SINCE), ("publish", SINCE))
            }
            tasks["report"] = add_task(conn, pipeline, "report", "ALERT")
            for later, earlier in (("stage", "land"), ("publish", "stage"), ("report", "publish")):
                add_dependency(conn, pipeline, tasks[later], tasks[earlier])
            yield conn, pipeline, tasks


def ended(chain, status="SUCCESS", **statuses):
    """End a run with ``status`` in which every task succeeded unless ``statuses`` says more."""
    conn, pipeline, tasks = chain
    outcome = {task: (statuses.get(code, "SUCCESS"),) for code, task in tasks.items()}
    return upstream_run(conn, pipeline, outcome, status)[0]


def since(chain, task):
    conn, pipeline, tasks = chain
    return last_complete_run(conn, pipeline, tasks[task], start_run(conn, pipeline))


def test_a_pipeline_that_never_succeeded_is_read_from_its_first_run(chain):
    ended(chain, "FAILED", publish="FAILED", report="SKIPPED")
    assert since(chain, "stage") == since(chain, "publish") == 0


def test_the_runs_that_failed_since_the_last_success_are_read_again(chain):
    ended(chain)
    complete = ended(chain)
    ended(chain, "FAILED", publish="FAILED", report="SKIPPED")
    ended(chain, "FAILED", report="FAILED")
    assert since(chain, "stage") == since(chain, "publish") == complete


@pytest.mark.parametrize("status", ["SKIPPED", "FAILED"])
def test_a_run_whose_rows_a_later_reader_left_is_prepared_again(chain, status):
    complete = ended(chain)
    ended(chain, publish=status)
    # The stage did its part, but what it prepared then was never published.
    assert since(chain, "stage") == since(chain, "publish") == complete
    published = ended(chain, stage=status)
    # Now the stage left rows behind, and the publisher has read all there was.
    assert since(chain, "stage") == complete
    assert since(chain, "publish") == published


def test_the_rows_of_a_paused_task_wait_for_it_whatever_outcome_the_pause_supplies(chain):
    conn, pipeline, tasks = chain
    complete, paused = ended(chain), start_run(conn, pipeline)
    for code in ("land", "stage", "report"):
        task_run(conn, tasks[code], paused)
    pause = standing_pauses.TaskPause(
        pause_id=1,
        pipeline_id=pipeline,
        task_id=tasks["publish"],
        outcome=RunStatus.SUCCESS,
        expires_at=None,
        paused_at=datetime.now(UTC),
        actor="operator",
        reason="maintenance",
    )
    standing_pauses.apply(conn, pause, paused)
    finish_run(conn, paused, "SUCCESS")
    assert since(chain, "stage") == since(chain, "publish") == complete


def test_a_skipped_task_that_reads_another_way_changes_nothing(chain):
    complete = ended(chain, land="SKIPPED", report="SKIPPED")
    assert since(chain, "stage") == since(chain, "publish") == complete


def test_a_task_added_later_reads_what_earlier_runs_wrote(chain):
    conn, pipeline, tasks = chain
    complete = ended(chain)
    tasks["export"] = add_task(conn, pipeline, "export", "SQL", SQL_ACTION="APPEND_TABLE", **SINCE)
    add_dependency(conn, pipeline, tasks["export"], tasks["stage"])
    assert since(chain, "export") == 0
    # What feeds the new task fills its table for it once; the others go on as before.
    assert since(chain, "stage") == 0
    assert since(chain, "publish") == complete


@pytest.mark.parametrize("readable", [True, False])
def test_a_wrong_task_graph_does_not_stop_the_purge(chain, readable):
    """It stops only its own pipeline, and `validate` passes over one that is switched off."""
    conn, _pipeline, tasks = chain
    complete = ended(chain)
    ended(chain, publish="SKIPPED")
    published = ended(chain, stage="SKIPPED")
    if not readable:
        conn.execute(
            text("UPDATE CFG_TASKS SET ACTIVE_FLAG='N' WHERE TASK_ID=:id"), {"id": tasks["land"]}
        )
    # Which of the two reads later is unknown then; from this run on, neither misses a row.
    assert runs_read_on_from(conn) == (f",{complete},{published}," if readable else f",{complete},")


def test_only_earlier_whole_runs_of_the_same_pipeline_count(chain):
    conn, pipeline, tasks = chain
    complete = ended(chain)
    selection = ended(chain)
    conn.execute(
        text("UPDATE AUD_PIPELINES_RUN_LOG SET TASK_SELECTION='publish' WHERE PIPELINE_RUN_ID=:r"),
        {"r": selection},
    )
    other = add_pipeline(conn, "OTHER")
    upstream_run(conn, other, {add_task(conn, other, "publish", "SQL", **SINCE): ("SUCCESS",)})
    assert since(chain, "publish") == complete
    # A run that is recovered after a later one succeeded still starts at its own beginning.
    assert last_complete_run(conn, pipeline, tasks["publish"], complete) == 0
