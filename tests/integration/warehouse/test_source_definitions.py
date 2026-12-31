"""Warehouse drift and repository source seeding on every local warehouse."""

import pytest

from etl_craft.core.enums import SqlAction
from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import HandlerError
from etl_craft.core.text import qualify
from etl_craft.services.catalog.collect import build_catalog
from etl_craft.services.catalog.site import write_site
from etl_craft.services.config_files import export_config, read_config_files, sync_config
from etl_craft.services.source_columns import warehouse_columns
from etl_craft.services.validate import validate
from fixtures.declared_types import check_declared_types
from fixtures.metadata import add_source_column, add_task
from fixtures.sql_load_rules import _rule, _setup_declared
from fixtures.sql_warehouse import warehouses


@pytest.mark.parametrize("action", [SqlAction.SCD1_MERGE, SqlAction.SCD2_MERGE])
def test_scd_engine_columns_match_the_action_contract(sql_world, action, tmp_path):
    world = sql_world
    select = "SELECT 1 AS id, 2 AS amount"
    world.setup("managed", select, action.lower())
    world.run(
        "writer",
        SQL_ACTION=f" {action.lower()} ",
        TARGET_OBJECT="managed",
        SELECT_QUERY=select,
        MERGE_KEY="id",
        MERGE_COMPARE_COLUMNS="amount",
    )
    catalog = build_catalog(world.engine_db, world.config, with_warehouse=True)
    folder = write_site(catalog, world.config, tmp_path / "site").folder
    assert "Engine managed" in (folder / "tables" / f"{world.schema}.managed.html").read_text()
    from etl_craft.core.enums import GapState
    from etl_craft.services.catalog.gaps import gap_snapshot

    snapshot = gap_snapshot(catalog)
    records = [r for r in snapshot.records if r.engine_managed]
    assert records and all(r.state == GapState.MATCH for r in records), [
        (r.column, r.declared, r.deployed, r.state) for r in records if r.state != GapState.MATCH
    ]
    assert {"created_by", "updated_by", "active_flag", "delete_flag", "hash_key"} <= {
        r.column for r in records
    }


def test_export_seeds_sources_and_validate_names_all_drift(sql_world, tmp_path):
    world = sql_world
    source = f"{world.schema}.source_feed"
    world.execute(
        f"CREATE TABLE {world.name('source_feed')} (id INTEGER, amount INTEGER, removed INTEGER)"
    )
    with world.engine_db.begin() as conn:
        add_task(
            conn,
            world.pipeline_id,
            "source_reader",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT=f"{world.schema}.output",
            SELECT_QUERY=f"SELECT id FROM {source}",
        )
    folder = tmp_path / "seed"
    result = export_config(world.engine_db, folder, config=world.config)
    assert result.rows["columns.csv"] == 3
    seeded_files = read_config_files(folder)
    source_rows = seeded_files.rows["tables.csv"]
    assert source_rows
    for row in source_rows.values():
        assert row.values["REJECT_RETENTION_DAYS"] is None
        assert row.values["SNAPSHOT_RETENTION_DAYS"] is None
        assert row.values["ORPHAN_RETENTION_DAYS"] is None
    loaded = sync_config(world.engine_db, world.config, read_config_files(folder), apply=True)
    assert not loaded.failed
    assert len([change for change in loaded.changes if change.file == "columns.csv"]) == 3
    export_config(world.engine_db, folder, config=world.config, overwrite=True)
    assert not sync_config(
        world.engine_db, world.config, read_config_files(folder), apply=False
    ).changes
    report = validate(world.engine_db, world.config)
    assert not [finding for finding in report.findings if finding.where.startswith("source ")]
    world.execute(f"ALTER TABLE {world.name('source_feed')} ADD COLUMN extra INTEGER")
    world.execute(f"ALTER TABLE {world.name('source_feed')} DROP COLUMN removed")
    world.execute(
        f"ALTER TABLE {world.name('source_feed')} ALTER COLUMN amount SET DATA TYPE BIGINT"
    )
    findings = [
        finding.message
        for finding in validate(world.engine_db, world.config).findings
        if finding.where == f"source {source}"
    ]
    assert len(findings) == 3
    assert any("adds column extra" in message for message in findings)
    assert any("lacks column removed" in message for message in findings)
    assert any("amount has warehouse type" in message for message in findings)
    catalog = build_catalog(world.engine_db, world.config, with_warehouse=True)
    table = catalog.tables[source]
    assert table.warehouse_checked and table.in_warehouse
    assert len(table.warehouse_findings) == 3
    assert table.columns["amount"].declared_type != table.columns["amount"].warehouse_type
    write_site(catalog, world.config, tmp_path / "catalog")
    html = (tmp_path / "catalog" / "tables" / f"{source}.html").read_text()
    assert "Declared type" in html and "Deployed type" in html
    assert "warehouse adds column extra" in html and "warehouse lacks column removed" in html

    with world.warehouse.connect() as conn:
        assert warehouse_columns(conn, world.config, f"{world.schema}.future_source") == []
    with world.engine_db.begin() as conn:
        add_source_column(conn, f"{world.schema}.future_source", "id", "INT", 1)
    assert not any(
        finding.where.endswith(".future_source")
        for finding in validate(world.engine_db, world.config).findings
    )


def test_catalog_finds_sql_target_gaps_without_flagging_audit_columns(sql_world):
    world = sql_world
    world.run(
        "documented_target",
        SQL_ACTION="CREATE_TABLE",
        TARGET_OBJECT="documented",
        SELECT_QUERY="SELECT 1 AS id, 2 AS removed",
    )
    world.execute(f"DROP TABLE {world.name('documented')}")
    world.execute(
        f"CREATE TABLE {world.name('documented')} "
        "(id INTEGER, extra INTEGER, row_id BIGINT, pipeline_id BIGINT, "
        "pipeline_run_id BIGINT, task_run_id BIGINT)"
    )
    table = build_catalog(world.engine_db, world.config, with_warehouse=True).tables[
        f"{world.schema}.documented"
    ]
    assert len(table.warehouse_findings) == 2
    assert any(
        "lacks documented column removed" in finding.message for finding in table.warehouse_findings
    )
    assert any(
        "adds undocumented column extra" in finding.message for finding in table.warehouse_findings
    )


def test_declared_nullability_and_kind_are_compared_with_deployed_structure(sql_world, tmp_path):
    from sqlalchemy import text

    world = sql_world
    source = f"{world.schema}.nullable_source"
    world.execute(f"CREATE TABLE {world.name('nullable_source')} (id INTEGER)")
    with world.engine_db.begin() as conn:
        add_task(
            conn,
            world.pipeline_id,
            "reader",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT=f"{world.schema}.output",
            SELECT_QUERY=f"SELECT id FROM {source}",
        )
    folder = tmp_path / "contracts"
    export_config(world.engine_db, folder, config=world.config)
    assert sync_config(world.engine_db, world.config, read_config_files(folder), apply=True).applied
    with world.engine_db.begin() as conn:
        conn.execute(text("UPDATE CFG_COLUMNS SET IS_NULLABLE='N' WHERE COLUMN_NAME='id'"))
        conn.execute(
            text("UPDATE CFG_TABLES SET OBJECT_KIND='VIEW' WHERE TABLE_NAME='nullable_source'")
        )
    findings = [
        finding.message
        for finding in validate(world.engine_db, world.config).findings
        if finding.where == f"source {source}"
    ]
    assert len(findings) == 2
    assert any("nullability Y, declared N" in message for message in findings)
    assert any("object kind TABLE, declared VIEW" in message for message in findings)
    table = build_catalog(world.engine_db, world.config, with_warehouse=True).tables[source]
    assert (table.declared_kind, table.warehouse_kind) == ("VIEW", "TABLE")
    assert (table.columns["id"].declared_nullable, table.columns["id"].warehouse_nullable) == (
        "N",
        "Y",
    )
    assert len(table.warehouse_findings) == 2


def _showing_ddl(config):
    """Return ``config`` with its profile showing the live DDL on table pages."""
    from dataclasses import replace

    return replace(config, docs_site=replace(config.docs_site, show_code=True, show_ddl=True))


def _document_contract(folder, table: str, prose: str, column: str, column_prose: str) -> None:
    """Add DOCUMENTATION to one table row and one column row of exported config files."""
    import csv

    for file, match, text_value in (
        ("tables.csv", {"TABLE_NAME": table}, prose),
        ("columns.csv", {"TABLE_NAME": table, "COLUMN_NAME": column}, column_prose),
    ):
        path = folder / file
        with path.open(newline="") as handle:
            rows = list(csv.DictReader(handle))
        for row in rows:
            row["DOCUMENTATION"] = text_value if all(row[k] == v for k, v in match.items()) else ""
        with path.open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)


def test_catalog_shows_contract_documentation_and_the_live_ddl_after_a_manual_alter(
    sql_world, tmp_path
):
    from etl_craft.services.catalog.document import catalog_document

    world = sql_world
    source = f"{world.schema}.documented"
    world.execute(f"CREATE TABLE {world.name('documented')} (id INTEGER, amount INTEGER)")
    with world.engine_db.begin() as conn:
        add_task(
            conn,
            world.pipeline_id,
            "reader",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT=f"{world.schema}.output",
            SELECT_QUERY=f"SELECT id, amount FROM {source}",
        )
    folder = tmp_path / "contracts"
    export_config(world.engine_db, folder, config=world.config)
    _document_contract(
        folder, "documented", "Orders, one row each.\n\nLoaded nightly.", "id", "Order id"
    )
    assert sync_config(world.engine_db, world.config, read_config_files(folder), apply=True).applied
    # A re-export keeps the documentation, so a later deploy does not erase it.
    export_config(world.engine_db, folder, config=world.config, overwrite=True)
    assert not sync_config(
        world.engine_db, world.config, read_config_files(folder), apply=False
    ).changes
    world.execute(f"ALTER TABLE {world.name('documented')} ADD COLUMN added_by_hand INTEGER")
    if world.kind == "postgres":
        world.execute(f"GRANT SELECT ON {world.name('documented')} TO PUBLIC")

    hidden = build_catalog(world.engine_db, world.config, with_warehouse=True).tables[source]
    assert hidden.ddl is None and hidden.grants is None and hidden.documentation is not None
    assert hidden.ddl_problem == (
        f"{source}: the live definition is not shown in this environment; set "
        "Show_ddl: true under Docs_site for this profile in craft-connector.yml to show it"
    )
    catalog = build_catalog(world.engine_db, _showing_ddl(world.config), with_warehouse=True)
    table = catalog.tables[source]
    assert table.documentation == "Orders, one row each.\n\nLoaded nightly."
    assert table.column_documentation == {"id": "Order id"}
    assert table.ddl is not None and "added_by_hand" in table.ddl.lower()
    assert "documented" in table.ddl.lower() and table.ddl_problem is None
    if world.kind == "postgres":
        assert f"GRANT SELECT ON TABLE {world.name('documented')} TO PUBLIC;" in table.grants
        assert any(", SELECT, " in grant for grant in table.grants)
    elif world.kind == "trino_iceberg":
        assert table.grants == () and table.grants_problem is None
    else:
        assert table.grants is None
        assert table.grants_problem == f"{source}: this warehouse has no table grants"
    tables = {t["name"]: t for t in catalog_document(catalog)["tables"]}
    output = tables[f"{world.schema}.output"]
    assert output["ddl"] is None
    assert output["ddl_problem"] == (
        f"{world.schema}.output is not deployed in the warehouse; run the task that creates it "
        "(SETUP_TABLE or CREATE_TABLE), then run etl-craft generate-docs --with-warehouse"
    )
    document = tables[source]
    assert document["documentation"] == table.documentation and document["ddl"] == table.ddl
    assert next(c for c in document["columns"] if c["name"] == "id")["documentation"] == "Order id"
    write_site(catalog, _showing_ddl(world.config), tmp_path / "site")
    html = (tmp_path / "site" / "tables" / f"{source}.html").read_text()
    assert "Loaded nightly." in html and "Order id" in html
    assert "Live definition" in html and "added_by_hand" in html.lower()
    # The grants follow the DDL in the same block.
    block = html[html.index('<h2 id="definition">') :]
    block = block[block.index("<pre>") : block.index("</pre>")]
    assert "added_by_hand" in block.lower()
    assert ("TO PUBLIC;" in block) == (world.kind == "postgres")

    offline = {
        t["name"]: t
        for t in catalog_document(build_catalog(world.engine_db, world.config))["tables"]
    }
    assert offline[source]["ddl"] is None
    assert offline[source]["ddl_problem"] == (
        f"{source}: this catalog was built without reading the warehouse; "
        "run etl-craft generate-docs --with-warehouse"
    )


@warehouses("duckdb", "postgres", "trino_iceberg")
def test_catalog_labels_warehouse_comments_where_the_contract_has_no_documentation(
    sql_world, tmp_path
):
    world = sql_world
    source = f"{world.schema}.commented"
    world.execute(f"CREATE TABLE {world.name('commented')} (id INTEGER)")
    world.execute(f"COMMENT ON TABLE {world.name('commented')} IS 'Set by hand'")
    world.execute(f"COMMENT ON COLUMN {world.name('commented')}.id IS 'Key by hand'")
    with world.engine_db.begin() as conn:
        add_source_column(conn, source, "id", "INTEGER", 1)
    catalog = build_catalog(world.engine_db, _showing_ddl(world.config), with_warehouse=True)
    table = catalog.tables[source]
    assert (table.documentation, table.warehouse_comment) == (None, "Set by hand")
    assert "set by hand" in (table.ddl or "").lower()
    assert table.columns["id"].comment == "Key by hand"
    write_site(catalog, world.config, tmp_path / "site")
    html = (tmp_path / "site" / "tables" / f"{source}.html").read_text()
    assert "Set by hand" in html
    assert "From the warehouse comment; tables.csv has no DOCUMENTATION." in html
    assert 'Key by hand</span> <span class="note">(warehouse comment)</span>' in html


def test_an_inactive_writer_leaves_the_contract_comparison_on(sql_world):
    from sqlalchemy import text

    world = sql_world
    source = f"{world.schema}.retired_feed"
    world.run(
        "land_source",
        SQL_ACTION="CREATE_TABLE",
        TARGET_OBJECT="retired_feed",
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, CAST(2 AS BIGINT) AS removed",
    )
    with world.engine_db.begin() as conn:
        conn.execute(
            text("UPDATE CFG_TASKS SET ACTIVE_FLAG='N' WHERE TASK_ID=:id"),
            {"id": world.tasks["land_source"]},
        )
        add_source_column(conn, source, "id", "VARCHAR", 1)
        add_source_column(conn, source, "missing", "INT", 2)
    findings = [
        finding.message
        for finding in validate(world.engine_db, world.config).findings
        if finding.where == f"source {source}"
    ]
    assert any("adds column removed" in message for message in findings)
    assert any("lacks column missing" in message for message in findings)
    assert any("id has warehouse type" in message for message in findings)
    table = build_catalog(world.engine_db, world.config, with_warehouse=True).tables[source]
    # Without an active writer the table is a plain source: its engine columns are compared too.
    assert any("adds column pipeline_run_id" in message for message in findings)
    assert table.warehouse_checked and len(table.warehouse_findings) == len(findings)
    assert not any(column.engine_managed for column in table.columns.values())
    assert table.columns["id"].declared_type == "VARCHAR"
    assert table.columns["id"].warehouse_type != "VARCHAR"


def test_a_merge_reading_engine_columns_of_a_contracted_stage_still_types_its_control(sql_world):
    world = sql_world
    world.setup(
        "stage_rows",
        "SELECT 1 AS id, CAST('v' AS VARCHAR(30)) AS name, CAST(FALSE AS BOOLEAN) AS locked",
        "append_table",
    )
    world.setup("controlled", "SELECT 1 AS id, CAST('v' AS VARCHAR(30)) AS name", "scd1_merge")
    with world.engine_db.begin() as conn:
        add_task(
            conn,
            world.pipeline_id,
            "stage_to_controlled",
            SQL_ACTION="SCD1_MERGE",
            TARGET_OBJECT=f"{world.schema}.controlled",
            MERGE_KEY="id",
            MERGE_COMPARE_COLUMNS="name",
            SELECT_QUERY=(
                "SELECT s.id AS id, s.name AS name, CAST(s.locked AS BOOLEAN) AS locked "
                f"FROM {world.schema}.stage_rows s WHERE s.row_id > 0"
            ),
        )
    messages = [finding.message for finding in validate(world.engine_db, world.config).findings]
    assert not any("staged LOCKED" in message for message in messages), messages


def test_a_contract_matches_the_table_setup_created_from_it(sql_world):
    """One columns.csv serves every warehouse, whichever type each stores for a declared one."""
    check_declared_types(sql_world, "portable")


@warehouses("postgres")
def test_a_load_casts_to_the_warehouses_own_name_for_a_declared_type(sql_world):
    """PostgreSQL has no type named DOUBLE; screening casts to double precision instead."""
    target = qualify(f"{sql_world.schema}.measured", sql_world.catalog)
    sql_world.setup(
        "measured",
        "SELECT CAST(NULL AS BIGINT) AS id, CAST(NULL AS DOUBLE PRECISION) AS ratio, "
        "CAST(NULL AS DOUBLE PRECISION) AS share WHERE 1=0",
        "APPEND_TABLE",
    )
    with sql_world.engine_db.begin() as conn:
        for position, (name, kind) in enumerate(
            (("id", "BIGINT"), ("ratio", "DOUBLE"), ("share", "FLOAT")), 1
        ):
            add_source_column(conn, target, name, kind, position)
    sql_world.run(
        "load",
        SQL_ACTION="APPEND_TABLE",
        TARGET_OBJECT="measured",
        SELECT_QUERY="SELECT CAST(1 AS BIGINT) AS id, '0.5' AS ratio, '0.25' AS share",
        load_rules=(_rule(None, LoadProblem.BAD_NUMBER, LoadAction.REJECT, 1),),
    )
    rows = sql_world.rows(f"SELECT id, ratio, share FROM {sql_world.name('measured')}")
    assert [tuple(row) for row in rows] == [(1, 0.5, 0.25)]


@warehouses("trino_iceberg")
def test_a_timestamp_declared_without_a_precision_keeps_its_microseconds(sql_world):
    """Trino reads TIMESTAMP as milliseconds, but the Iceberg column holds microseconds."""
    _setup_declared(
        sql_world,
        "stamped",
        [("local_at", "TIMESTAMP", "Y"), ("seen_at", "TIMESTAMP WITH TIME ZONE", "Y")],
        "APPEND_TABLE",
    )
    sql_world.run(
        "load",
        SQL_ACTION="APPEND_TABLE",
        TARGET_OBJECT="stamped",
        SELECT_QUERY="SELECT '2026-12-26 05:00:00.654321' AS local_at, "
        "'2026-12-26T10:30:00.123456+05:30' AS seen_at",
    )
    rows = sql_world.rows(f"SELECT local_at, seen_at FROM {sql_world.name('stamped')}")
    assert [[value.microsecond for value in row] for row in rows] == [[654321, 123456]]


@warehouses("duckdb")
def test_a_type_the_warehouse_refuses_points_at_the_contract(sql_world):
    """DuckDB keeps zoned timestamps in microseconds, so no other precision is stored for one."""
    with sql_world.engine_db.begin() as conn:
        add_source_column(
            conn, f"{sql_world.schema}.built", "seen_at", "TIMESTAMP(3) WITH TIME ZONE", 1
        )
    with pytest.raises(HandlerError, match=r"correct the target's types in columns\.csv"):
        sql_world.run(
            "setup", SQL_ACTION="SETUP_TABLE", TARGET_OBJECT="built", SETUP_FOR="append_table"
        )


@warehouses("postgres")
def test_a_timestamp_without_a_precision_matches_a_contract_declaring_microseconds(sql_world):
    """PostgreSQL stores microseconds for a timestamp created without a precision."""
    world = sql_world
    world.execute(
        f"CREATE TABLE {world.name('stamped')} (at_utc TIMESTAMP WITH TIME ZONE, "
        "at_local TIMESTAMP, at_millis TIMESTAMP WITH TIME ZONE)"
    )
    target = f"{world.schema}.stamped"
    with world.engine_db.begin() as conn:
        add_task(
            conn,
            world.pipeline_id,
            "stamped_reader",
            SQL_ACTION="CREATE_TABLE",
            TARGET_OBJECT=f"{world.schema}.output",
            SELECT_QUERY=f"SELECT at_utc FROM {target}",
        )
        add_source_column(conn, target, "at_utc", "TIMESTAMP(6) WITH TIME ZONE", 1)
        add_source_column(conn, target, "at_local", "TIMESTAMP(6)", 2)
        add_source_column(conn, target, "at_millis", "TIMESTAMP(3) WITH TIME ZONE", 3)
    drift = [
        finding.message
        for finding in validate(world.engine_db, world.config).findings
        if finding.where == f"source {target}"
    ]
    assert len(drift) == 1, drift
    assert "column at_millis has warehouse type timestamp(6) with time zone" in drift[0]
