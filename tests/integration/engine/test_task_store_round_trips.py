"""Both Engine DBs batch task metadata without changing exact-run peer selection."""

import pytest

from etl_craft.core.enums import RunStatus, SqlAction
from etl_craft.dialects.engine import for_engine
from etl_craft.engine import locks, transitions
from etl_craft.engine.task_store import LocalTaskStore, TargetState, TaskIdentity
from etl_craft.handlers.resources import LocalLocker
from fixtures.metadata import add_pipeline, add_task, start_run
from fixtures.round_trips import count_round_trips

pytestmark = pytest.mark.usefixtures("selected_default_project")


def test_task_state_batches_peer_statuses_and_target_contracts(engine_db):
    db = engine_db.engine
    with db.begin() as conn:
        pipeline = add_pipeline(conn, "P")
        peers = [
            add_task(
                conn,
                pipeline,
                code,
                "SQL",
                SQL_ACTION="CREATE_TABLE",
                TARGET_OBJECT="catalog.schema.target",
                SELECT_QUERY="SELECT 1 AS id",
            )
            for code in ("first", "second")
        ]
        selected = add_task(
            conn,
            pipeline,
            "drop",
            "SQL",
            SQL_ACTION="DROP_TABLE",
            TARGET_OBJECT="catalog.schema.target",
        )
        run = start_run(conn, pipeline)
        for task in peers:
            binding = transitions.find_or_create_task_run(conn, task, run)
            transitions.finish_task_run(conn, binding.task_run_id, status=RunStatus.SUCCESS)
    store = LocalTaskStore(
        db,
        engine_db.config,
        TaskIdentity(pipeline, selected, run, 0, None, None),
        LocalLocker(db, engine_db.config),
    )
    lock = locks.target("catalog.schema.target", "catalog")
    with store.hold(lock.key, lock.name, 1), count_round_trips(db) as counter:
        state = store.state(SqlAction.DROP_TABLE)
        assert {peer.task_id for peer in state.peers} == set(peers)
        assert state.peer_statuses == {str(task): RunStatus.SUCCESS for task in peers}
        assert store.target("catalog.schema.target") == TargetState(None, None)
    overhead = 1 if for_engine(db).supports_api_replicas else 0
    assert counter.result()["engine_statements"] == 1 + overhead
    assert counter.result()["engine_transactions"] == 1


def test_landing_contract_uses_its_admitted_project(engine_db):
    import json

    from etl_craft.core.definitions import Definition
    from etl_craft.engine.task_store import LocalTaskStore, TaskIdentity
    from etl_craft.handlers.resources import LocalLocker

    rows = {
        "CFG_PIPELINES": [{"pipeline_id": 87, "project_id": 2}],
        "CFG_TASKS": [
            {
                "task_id": 91,
                "pipeline_id": 87,
                "task_type": "PYTHON",
                "target_active_flag": "Y",
                "target_table_id": 93,
            }
        ],
        "CFG_TABLES": [
            {
                "table_id": 93,
                "project_id": 2,
                "catalog_name": None,
                "schema_name": "lnd",
                "table_name": "admitted",
                "object_type": None,
                "active_flag": "Y",
            }
        ],
        "CFG_COLUMNS": [
            {
                "table_id": 93,
                "column_name": "id",
                "data_type": "BIGINT",
                "column_position": 1,
                "nullable_flag": "Y",
                "documentation": None,
                "active_flag": "Y",
            }
        ],
    }
    image = {name: {"columns": list(records[0]), "rows": records} for name, records in rows.items()}
    image["CFG_TASK_PARAMETERS"] = {
        "columns": ["task_id", "parameter_name", "parameter_value", "active_flag"],
        "rows": [],
    }
    definition = Definition.read(json.dumps({"_version": 2} | image))
    from dataclasses import replace

    from etl_craft.config import ConnectionProfile

    config = replace(
        engine_db.config,
        warehouse=ConnectionProfile("WAREHOUSE", "dev", "jdbc:duckdb:warehouse.db", "", "NONE"),
    )
    store = LocalTaskStore(
        engine_db.engine,
        config,
        TaskIdentity(87, 91, 1, 1, None, None),
        LocalLocker(engine_db.engine, engine_db.config),
        definition,
    )
    contract = store.state().landing
    assert contract is not None
    assert contract.columns == (("id", "BIGINT"),)
