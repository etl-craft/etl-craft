"""A catalog table's live DDL: each warehouse's own read, and why a page has none."""

from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import ProgrammingError

from etl_craft.dialects.warehouse import for_key
from etl_craft.services.catalog.collect import TableAsset
from etl_craft.services.catalog.gaps import WarehouseFinding
from etl_craft.services.catalog.live import definition_problem, read_definition

pytestmark = pytest.mark.unit


def _statement(conn: MagicMock) -> str:
    return str(conn.execute.call_args_list[0].args[0])


@pytest.mark.parametrize(
    ("key", "kind", "expected"),
    [
        ("snowflake", "TABLE", "SELECT GET_DDL(:kind, :target)"),
        ("databricks", "VIEW", "SHOW CREATE TABLE warehouse.sales.orders"),
        ("trino_iceberg", "VIEW", "SHOW CREATE VIEW warehouse.sales.orders"),
        ("trino_iceberg", "TABLE", "SHOW CREATE TABLE warehouse.sales.orders"),
    ],
)
def test_each_warehouse_reads_its_own_stored_definition(key, kind, expected):
    conn = MagicMock()
    conn.execute.return_value.scalar_one.return_value = "CREATE TABLE ..."
    assert for_key(key).live_definition(conn, "warehouse.sales.orders", kind) == "CREATE TABLE ..."
    assert _statement(conn) == expected
    if key == "snowflake":
        assert conn.execute.call_args_list[0].args[1] == {
            "kind": kind,
            "target": "warehouse.sales.orders",
        }


def test_a_refused_definition_read_names_the_table_the_error_and_the_remedy():
    table = TableAsset("sales.orders", in_warehouse=True, warehouse_checked=True)
    dialect = MagicMock()
    dialect.live_definition.side_effect = ProgrammingError(
        "SHOW", {}, Exception("Insufficient privileges to operate on table ORDERS\nmore")
    )
    read_definition(dialect, MagicMock(), table, "warehouse.sales.orders", ddl=True)
    assert table.ddl is None
    assert definition_problem(table) == (
        "sales.orders: the warehouse did not return its definition (Insufficient privileges "
        "to operate on table ORDERS); grant the warehouse user permission to read the "
        "definition of warehouse.sales.orders, then run etl-craft generate-docs --with-warehouse"
    )


def test_an_unreadable_name_keeps_the_comparison_reason_and_its_remedy():
    table = TableAsset("orders")
    table.warehouse_findings.append(
        WarehouseFinding.unavailable(
            "comparison unavailable: 'orders' needs schema.table or catalog.schema.table; "
            "qualify the source SQL or table contract"
        )
    )
    assert definition_problem(table) == (
        "orders: comparison unavailable: 'orders' needs schema.table or catalog.schema.table; "
        "qualify the source SQL or table contract"
    )


def test_with_the_profile_off_the_ddl_is_never_read_but_comments_are():
    table = TableAsset("sales.orders", in_warehouse=True, warehouse_checked=True)
    dialect = MagicMock()
    dialect.table_comment.return_value = "Set by hand"
    dialect.column_comments.return_value = {}
    read_definition(dialect, MagicMock(), table, "warehouse.sales.orders", ddl=False)
    dialect.live_definition.assert_not_called()
    assert table.warehouse_comment == "Set by hand"
    assert definition_problem(table) == (
        "sales.orders: the live definition is not shown in this environment; set "
        "Show_definition: true under Docs_site for this profile in craft-connector.yml to show it"
    )


@pytest.mark.parametrize(
    ("key", "grantee", "expected"),
    [
        ("snowflake", "ANALYST", "GRANT SELECT ON TABLE w.s.t TO ROLE ANALYST;"),
        ("databricks", "ann@example.com", "GRANT SELECT ON TABLE w.s.t TO `ann@example.com`;"),
        ("postgres", "PUBLIC", "GRANT SELECT ON TABLE w.s.t TO PUBLIC;"),
        ("postgres", "Reporting", 'GRANT SELECT ON TABLE w.s.t TO "Reporting";'),
        ("trino_iceberg", "analyst", "GRANT SELECT ON TABLE w.s.t TO analyst;"),
    ],
)
def test_each_warehouse_writes_grants_its_own_way(key, grantee, expected):
    assert for_key(key).grant_statement("SELECT", "w.s.t", grantee) == expected


def test_grants_are_one_statement_per_grantee_and_a_refusal_keeps_the_ddl():
    conn = MagicMock()
    conn.execute.return_value.mappings.return_value = [
        {"GRANTEE": "ANALYST", "PRIVILEGE_TYPE": "SELECT"},
        {"GRANTEE": "ANALYST", "PRIVILEGE_TYPE": "INSERT"},
        {"GRANTEE": "OWNER", "PRIVILEGE_TYPE": "OWNERSHIP"},
    ]
    assert for_key("snowflake").live_grants(conn, "w.s.t") == (
        "GRANT INSERT, SELECT ON TABLE w.s.t TO ROLE ANALYST;",
        "GRANT OWNERSHIP ON TABLE w.s.t TO ROLE OWNER;",
    )
    table = TableAsset("s.t", in_warehouse=True, warehouse_checked=True)
    dialect = MagicMock()
    dialect.live_definition.return_value = "CREATE TABLE s.t (id INT)"
    dialect.column_comments.return_value = {}
    dialect.live_grants.side_effect = ProgrammingError("SELECT", {}, Exception("denied"))
    read_definition(dialect, MagicMock(), table, "w.s.t", ddl=True)
    assert table.ddl == "CREATE TABLE s.t (id INT)" and table.grants is None
    assert table.grants_problem == (
        "s.t: the warehouse did not list its grants (denied); grant the warehouse user "
        "permission to read the privileges on w.s.t, then run etl-craft generate-docs "
        "--with-warehouse"
    )
