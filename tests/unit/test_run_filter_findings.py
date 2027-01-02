"""``validate`` names the tasks that miss or repeat the rows a failed run left behind."""

import pytest

from etl_craft.config import ConnectionProfile, ConnectorConfig, SourceConfig
from etl_craft.engine.repository.validation import ActiveTask
from etl_craft.handlers.registry import TaskContext
from etl_craft.services.run_filters import PipelineTasks, findings

pytestmark = pytest.mark.unit

THIS_RUN = "true"
SINCE = "SINCE_LAST_SUCCESS"
FROM_PEOPLE = "SELECT id FROM ods.people WHERE $$pipeline_run_id_filter"
MERGE_PEOPLE = {"SQL_ACTION": "SCD1_MERGE", "TARGET_OBJECT": "ods.people"}
CLEAR_COPY = {"SQL_ACTION": "DELETE_ROWS", "TARGET_OBJECT": "ods.copy"}


def found(tmp_path, params, *, mode="RUN", others=(MERGE_PEOPLE,), before=()):
    """Return what ``validate`` says about task 1, which runs beside ``others`` (tasks 2, 3...)."""
    config = ConnectorConfig(
        source=SourceConfig(type="environment"),
        engine=ConnectionProfile("ENGINE", "dev", "jdbc:sqlite:e.db", "", "NONE"),
        warehouse=ConnectionProfile(
            "WAREHOUSE", "dev", "jdbc:duckdb:lake.duckdb", "", "NONE", schema="ods"
        ),
        config_path=tmp_path / "craft-connector.yml",
    )
    every = {1: params} | dict(enumerate(others, 2))
    tasks = [ActiveTask(i, 1, "P", f"task_{i}", "SQL", "INCREMENTAL") for i in every]
    context = TaskContext(config, 1, "P", 1, "task_1", 0, 0, 0, "SQL", "INCREMENTAL", params)
    return findings(None, context, PipelineTasks(mode, tasks, every, before))


def reader(run_filter, select=FROM_PEOPLE, action="OVERWRITE_TABLE", **params):
    return {
        "SQL_ACTION": action,
        "TARGET_OBJECT": "ods.copy",
        "SELECT_QUERY": select,
        "PIPELINE_RUN_ID_FILTER": run_filter,
        **params,
    }


@pytest.mark.parametrize(
    "select",
    [
        FROM_PEOPLE,
        "SELECT id FROM people WHERE $$pipeline_run_id_filter",
        "SELECT p.id FROM lake.ODS.People p JOIN ods.region r ON r.id = p.region_id "
        "WHERE p.ec_active_flag = 'Y' AND $$pipeline_run_id_filter",
        "WITH changed AS (SELECT * FROM ods.people WHERE $$pipeline_run_id_filter) "
        "SELECT id FROM changed",
        "WITH p AS (SELECT * FROM ods.people) "
        "SELECT id FROM (SELECT * FROM p) x WHERE $$pipeline_run_id_filter",
        "SELECT id FROM ods.region UNION ALL "
        "SELECT id FROM (SELECT * FROM ods.region UNION ALL SELECT * FROM ods.people) x "
        "WHERE $$pipeline_run_id_filter",
        "SELECT id FROM (SELECT id, ec_pipeline_run_id FROM ods.region UNION ALL "
        "SELECT id, max(ec_pipeline_run_id) FROM ods.people GROUP BY id) x "
        "WHERE $$pipeline_run_id_filter",
        "WITH p (id, ec_pipeline_run_id) AS (SELECT id, max(ec_pipeline_run_id) FROM ods.people "
        "GROUP BY id) SELECT id FROM p WHERE $$pipeline_run_id_filter",
        "WITH RECURSIVE p AS (SELECT id, ec_pipeline_run_id FROM ods.people UNION ALL "
        "SELECT p.id, p.ec_pipeline_run_id FROM p JOIN ods.region r ON r.id = p.id) "
        "SELECT id FROM p WHERE $$pipeline_run_id_filter",
    ],
)
def test_a_run_pipeline_misses_rows_that_a_failed_run_merged(tmp_path, select):
    [(failed, finding)] = found(tmp_path, reader(THIS_RUN, select))
    assert not failed
    assert finding.startswith("reads only its own run's rows of ods.people, which task_2 merges")
    assert finding.endswith("set PIPELINE_RUN_ID_FILTER=SINCE_LAST_SUCCESS")
    assert found(tmp_path, reader(SINCE, select)) == []
    # Positions that stay with the failed run are read when that run is recovered.
    assert found(tmp_path, reader(THIS_RUN, select), mode="TASK") == []


@pytest.mark.parametrize(
    ("select", "others"),
    [
        (FROM_PEOPLE, ({"SQL_ACTION": "OVERWRITE_TABLE", "TARGET_OBJECT": "ods.people"},)),
        (
            "SELECT id FROM ods.landed WHERE $$pipeline_run_id_filter "
            "AND id NOT IN (SELECT id FROM ods.people)",
            (MERGE_PEOPLE,),
        ),
        (
            "WITH known AS (SELECT DISTINCT region_id FROM ods.people) SELECT l.id "
            "FROM ods.landed l JOIN known k ON k.region_id = l.region_id "
            "WHERE $$pipeline_run_id_filter",
            (MERGE_PEOPLE,),
        ),
        (
            "SELECT id FROM (SELECT l.id, l.ec_pipeline_run_id FROM ods.landed l "
            "JOIN ods.people p ON p.id = l.id) x WHERE $$pipeline_run_id_filter",
            (MERGE_PEOPLE,),
        ),
        (
            "SELECT id FROM (SELECT l.*, p.name FROM ods.landed l "
            "JOIN ods.people p ON p.id = l.id) x WHERE $$pipeline_run_id_filter",
            (MERGE_PEOPLE,),
        ),
        (
            "SELECT l.id FROM ods.landed l JOIN (SELECT * EXCLUDE (ec_pipeline_run_id) "
            "FROM ods.people) p ON p.id = l.id WHERE $$pipeline_run_id_filter",
            (MERGE_PEOPLE,),
        ),
        (
            "SELECT l.id FROM ods.landed l JOIN (SELECT p.* RENAME (ec_pipeline_run_id AS "
            "written_by) "
            "FROM ods.people p) p ON p.id = l.id WHERE $$pipeline_run_id_filter",
            (MERGE_PEOPLE,),
        ),
    ],
    ids=[
        "a table that each run fills again",
        "a table in a subquery of the filter's SELECT",
        "a joined table without the run's column",
        "a table joined to the one with the run's column",
        "a table joined to the one whose columns are all taken",
        "a joined table that leaves the run's column out",
        "a joined table that renames the run's column",
    ],
)
def test_other_tables_raise_no_finding(tmp_path, select, others):
    assert found(tmp_path, reader(THIS_RUN, select), others=others) == []


def test_a_merge_of_several_runs_rows_needs_an_order(tmp_path):
    landed = "SELECT id FROM ods.landed WHERE $$pipeline_run_id_filter"
    columns = {"MERGE_KEY": "id", "MERGE_COMPARE_COLUMNS": "name"}
    merge = reader(SINCE, landed, "SCD2_MERGE", **columns)
    [(failed, finding)] = found(tmp_path, merge)
    assert not failed
    assert "without MERGE_DEDUPE_ORDER: after a failed run ods.landed can hold" in finding
    assert found(tmp_path, merge | {"MERGE_DEDUPE_ORDER": "changed_at DESC"}) == []
    # A merged table holds each key once, whichever run wrote it last.
    assert found(tmp_path, merge | {"SELECT_QUERY": FROM_PEOPLE}) == []


def test_an_append_of_several_runs_rows_repeats_them(tmp_path):
    append = reader(SINCE, action="APPEND_TABLE")
    [(failed, finding)] = found(tmp_path, append, mode="TASK", others=(MERGE_PEOPLE, CLEAR_COPY))
    assert not failed
    assert "SQL_ACTION APPEND_TABLE with PIPELINE_RUN_ID_FILTER=SINCE_LAST_SUCCESS" in finding
    assert finding.endswith("or set PIPELINE_RUN_ID_FILTER=true")
    cleared = {"others": (MERGE_PEOPLE, CLEAR_COPY), "before": (2, 3)}
    assert found(tmp_path, append, mode="TASK", **cleared) == []
    assert found(tmp_path, reader(THIS_RUN, action="APPEND_TABLE"), mode="TASK") == []
