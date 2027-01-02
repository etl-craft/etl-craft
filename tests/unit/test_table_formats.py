"""Warehouse metadata distinguishes table formats independently of the requested dialect."""

import json
from unittest.mock import Mock

import pytest
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.core.enums import TableFormat
from etl_craft.core.errors import HandlerError
from etl_craft.dialects.warehouse import for_key
from etl_craft.handlers.sql.session import Session
from etl_craft.warehouse.screening import REJECT_AUDIT, RejectSaveRequest, save_rejects

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("key", ["databricks", "databricks_iceberg"])
@pytest.mark.parametrize("serialized", ["mapping", "json", "pairs"])
@pytest.mark.parametrize(
    "enabled,expected",
    [("", "NATIVE"), ("iceberg", "ICEBERG"), ("hudi, ICEBERG", "ICEBERG"), ("hudi", "NATIVE")],
)
def test_delta_uniform_is_read_from_existing_properties(key, serialized, enabled, expected):
    props = {"delta.universalFormat.enabledFormats": enabled}
    conn = Mock()
    conn.execute.return_value.mappings.return_value.one.return_value = {
        "format": "delta",
        "properties": json.dumps(props)
        if serialized == "json"
        else list(props.items())
        if serialized == "pairs"
        else props,
    }
    assert for_key(key).existing_table_format(conn, "cat.s.t") == expected


def test_unsupported_delta_provider_is_refused():
    conn = Mock()
    conn.execute.return_value.mappings.return_value.one.return_value = {"format": "parquet"}
    with pytest.raises(HandlerError, match="existing storage format is 'parquet'"):
        for_key("databricks").existing_table_format(conn, "cat.s.t")


@pytest.mark.parametrize("key", ["snowflake", "snowflake_iceberg"])
@pytest.mark.parametrize("flag,expected", [("YES", "ICEBERG"), ("NO", "NATIVE")])
def test_snowflake_uses_the_targets_database(key, flag, expected):
    conn = Mock()
    conn.execute.return_value.scalar_one.return_value = flag
    assert for_key(key).existing_table_format(conn, "other.S.T") == expected
    sql, params = conn.execute.call_args.args
    assert "other.information_schema.tables" in str(sql)
    assert params == {"schema": "S", "table": "T"}


def test_unknown_snowflake_metadata_is_not_assumed_native():
    conn = Mock()
    conn.execute.return_value.scalar_one.return_value = None
    with pytest.raises(HandlerError, match="IS_ICEBERG='NONE'"):
        for_key("snowflake").existing_table_format(conn, "cat.s.t")


def test_format_metadata_errors_name_the_action_and_target(monkeypatch):
    # A Mock connection takes no SQLAlchemy event listeners.
    monkeypatch.setattr("etl_craft.handlers.sql.session.event", Mock())
    dialect = Mock()
    dialect.existing_table_format.side_effect = SQLAlchemyError("no access")
    session = Session(
        Mock(),
        dialect,
        catalog="cat",
        action="CREATE_TABLE",
        target_object="s.t",
        task_run_id=1,
        params={},
    )
    with pytest.raises(
        HandlerError, match=r"CREATE_TABLE cat\.s\.t: read the existing table format failed"
    ):
        session.check_target_format()


@pytest.mark.parametrize(
    "key,expected",
    [
        ("postgres", TableFormat.NATIVE),
        ("duckdb", TableFormat.NATIVE),
        ("trino_iceberg", TableFormat.ICEBERG),
        ("duckdb_iceberg", TableFormat.ICEBERG),
    ],
)
def test_fixed_format_warehouses_need_no_metadata_lookup(key, expected):
    conn = Mock()
    assert for_key(key).existing_table_format(conn, "cat.s.t") == expected
    conn.execute.assert_not_called()


@pytest.mark.parametrize("properties", [None, "{", [1]])
def test_unreadable_delta_metadata_is_refused(properties):
    conn = Mock()
    conn.execute.return_value.mappings.return_value.one.return_value = {
        "format": "delta",
        "properties": properties,
    }
    with pytest.raises(HandlerError, match="cannot read table properties"):
        for_key("databricks").existing_table_format(conn, "cat.s.t")


@pytest.mark.parametrize(
    "key, keyword",
    [
        ("snowflake", "ALTER TABLE"),
        ("snowflake_iceberg", "ALTER ICEBERG TABLE"),
    ],
)
def test_snowflake_rename_keeps_the_explicit_destination_namespace(key, keyword, monkeypatch):
    monkeypatch.setattr("etl_craft.handlers.sql.session.event", Mock())
    conn = Mock()
    session = Session(
        conn,
        for_key(key),
        catalog="active",
        action="CREATE_TABLE",
        target_object="other.schema.target",
        task_run_id=1,
        params={},
    )
    session.rename("other.schema.candidate", "other.schema.target")
    assert str(conn.execute.call_args.args[0]) == (
        f"{keyword} other.schema.candidate RENAME TO other.schema.target"
    )


def test_an_iceberg_tasks_native_stage_uses_native_alter():
    dialect = for_key("snowflake_iceberg")
    assert dialect.add_column_sql("stage", "EC_ROW_HASH", "VARCHAR(32)", target=False) == (
        "ALTER TABLE stage ADD COLUMN EC_ROW_HASH VARCHAR(32)"
    )
    assert dialect.add_column_sql("target", "value", "VARCHAR", target=True) == (
        "ALTER ICEBERG TABLE target ADD COLUMN value VARCHAR"
    )


def test_an_iceberg_targets_native_rejects_table_gains_columns_with_native_alter():
    """Snowflake refuses ALTER ICEBERG TABLE on the ordinary table that holds rejected rows."""
    statements = []
    save_rejects(
        RejectSaveRequest(
            dialect=for_key("snowflake_iceberg"),
            target="orders",
            checked="checked",
            names=["id", "added"],
            rejected=0,
            stamp={},
            task_run_id=1,
            existing_columns={
                "id",
                *(name.lower() for name in REJECT_AUDIT),
                "reject_reason",
                "reject_column",
            },
            run_query=lambda sql, params=None, *, step: statements.append(sql),
            create_side_table=Mock(),
        )
    )
    assert statements[0] == "ALTER TABLE orders__rejects ADD COLUMN added VARCHAR"


@pytest.mark.parametrize(
    ("key", "kind", "added"),
    [
        ("snowflake_iceberg", "VARCHAR(512)", "VARCHAR"),
        ("snowflake_iceberg", "TIMESTAMP(6) WITH TIME ZONE", "TIMESTAMP_LTZ(6)"),
        ("snowflake", "VARCHAR(512)", "VARCHAR(512)"),
    ],
)
def test_an_added_column_has_the_type_its_table_stores(key, kind, added):
    """Snowflake refuses a text length on an Iceberg table's new column."""
    sql = for_key(key).add_column_sql("target", "item_key", kind, target=True)
    assert sql.endswith(f" target ADD COLUMN item_key {added}")


def test_databricks_view_metadata_needs_no_table_provider():
    dialect = for_key("databricks")
    conn = Mock()
    conn.execute.return_value.scalar_one.return_value = json.dumps(
        {"type": "VIEW", "columns": [{"name": "id", "type": {"name": "bigint"}, "nullable": True}]}
    )
    found = dialect.read_metadata(conn, "catalog.schema.view")
    assert found.columns == (("id", "BIGINT", None, None, "YES"),)
    assert found.table_format is None


@pytest.mark.parametrize("key", ["snowflake", "snowflake_iceberg"])
def test_relation_read_also_supplies_the_storage_guard(key, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    monkeypatch.setattr("etl_craft.handlers.sql.session.event", Mock())
    dialect = for_key(key)
    conn = Mock()
    result = MagicMock()
    result.__iter__.return_value = iter([SimpleNamespace(position=0, table_type="BASE TABLE")])
    result.mappings.return_value = [
        {"position": 0, "table_type": "BASE TABLE", "table_format": dialect.spec.table_format}
    ]
    conn.execute.return_value = result
    monkeypatch.setattr(
        dialect, "existing_table_format", Mock(side_effect=AssertionError("second read"))
    )
    session = Session(
        conn,
        dialect,
        catalog="cat",
        action="SCD1_MERGE",
        target_object="s.target",
        task_run_id=1,
        params={},
    )
    assert session.relation_types(("cat.s.target",)) == {0: "BASE TABLE"}
    session.check_target_format()
    assert conn.execute.call_count == 1
    assert "AS table_format" in str(conn.execute.call_args.args[0])
