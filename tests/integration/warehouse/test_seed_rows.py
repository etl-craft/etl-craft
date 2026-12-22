"""Declared seeds retain exact rows, merge hashes and lifecycle columns on every warehouse."""

import hashlib

import pytest

from etl_craft.core.enums import SqlAction
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.handlers.sql.seed import replace_seed
from fixtures.seed_columns import seed_session
from fixtures.sql_warehouse import warehouses


@pytest.mark.parametrize("merge", [None, SqlAction.SCD1_MERGE, SqlAction.SCD2_MERGE])
def test_seed_replacement_retains_declared_values_and_merge_shape(sql_world, merge):
    w = sql_world
    columns = (("id", "INTEGER"), ("name", "VARCHAR(40)"))
    for rows in ([{"id": 1, "name": "Ada"}, {"id": 2, "name": "Bo"}], [{"id": 3, "name": "Cy"}]):
        with seed_session(w, f"{w.schema}.reference") as session:
            replace_seed(
                session,
                columns,
                rows,
                None if merge is None else (merge, ("name",)),
                "deployer",
            )
        actual = w.rows(f"SELECT id,name FROM {w.name('reference')} ORDER BY id")
        assert actual == [(row["id"], row["name"]) for row in rows]
        if merge:
            result = w.rows(
                f"SELECT "
                "id,HASH_KEY,CREATED_BY,UPDATED_BY,ACTIVE_FLAG,DELETE_FLAG,"
                f"PIPELINE_RUN_ID,TASK_RUN_ID FROM {w.name('reference')} ORDER BY id"
            )
            assert w.rows(
                f"SELECT COUNT(*) FROM {w.name('reference')} "
                "WHERE ETL_PROTECTION IS NULL OR ETL_ROW_FINGERPRINT IS NULL"
            ) == [(0,)]
            assert result == [
                (
                    row["id"],
                    hashlib.md5(f"V{len(row['name'])}:{row['name']}".encode()).hexdigest(),
                    "deployer",
                    "deployer",
                    "Y",
                    "N",
                    None,
                    None,
                )
                for row in rows
            ]
    if merge:
        from etl_craft.engine.repository.hash_versions import save_hash_version

        with selected_project(1), w.engine_db.begin() as conn:
            save_hash_version(conn, w.name("reference"), 2)
        from etl_craft.core.actor import Actor, ActorKind
        from etl_craft.core.enums import ActionName, ApiRole
        from etl_craft.services.operations import OperationContext
        from fixtures.actions import act

        w.task(
            "reference_writer",
            SQL_ACTION=merge,
            TARGET_OBJECT="reference",
            SELECT_QUERY="SELECT 3 AS id,CAST('Cy' AS VARCHAR(40)) AS name",
            MERGE_KEY="id",
            MERGE_COMPARE_COLUMNS="name",
        )
        ctx = OperationContext(
            w.engine_db, w.config, Actor("steward", ActorKind.USER), role=ApiRole.ADMIN
        )
        act(
            ctx,
            ActionName.DATA_EDIT,
            pipeline_code="P",
            task_code="reference_writer",
            key={"id": 3},
            values={"name": "Corrected"},
            reason="correct reference",
        )
        assert w.rows(f"SELECT name FROM {w.name('reference')} WHERE ACTIVE_FLAG='Y'") == [
            ("Corrected",)
        ]


def test_seed_omitted_columns_are_typed_null(sql_world, tmp_path):
    from fixtures.seed_columns import check_omitted_seed_columns

    check_omitted_seed_columns(sql_world, tmp_path / "seed")


@warehouses("duckdb", "postgres", "trino_iceberg")
def test_bad_bigint_seed_names_the_value_and_remedy(sql_world, tmp_path):
    from etl_craft.core.errors import MetadataError
    from etl_craft.services.seeds import Seed, cast_rows

    world = sql_world
    seed = Seed(
        tmp_path, (world.catalog, world.schema, "reference"), (("id", "BIGINT"),), ("id",), "test"
    )
    (tmp_path / "data.csv").write_text("id\nx\n")
    with (
        seed_session(world, f"{world.schema}.reference") as session,
        pytest.raises(MetadataError) as refused,
    ):
        cast_rows(session.conn, seed, session.dialect)
    message = str(refused.value)
    for part in (
        str(tmp_path / "data.csv"),
        "row 2",
        "column id",
        "value='x'",
        "expected BIGINT",
        "correct this seed value",
    ):
        assert part in message
    assert "reference" not in world.tables()
