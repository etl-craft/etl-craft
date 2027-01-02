"""Canonical hashes and explicit upgrades on every local warehouse."""

import hashlib

import pytest
from sqlalchemy import text

from etl_craft.core.enums import SqlAction
from etl_craft.core.errors import HandlerError
from etl_craft.engine.repository.hash_versions import clear_hash_version, fetch_hash_version
from etl_craft.engine.repository.pipelines import selected_project
from etl_craft.engine.repository.tasks import fetch_task_parameters
from etl_craft.handlers import sql
from etl_craft.services.rehash import rehash
from etl_craft.warehouse.connection import warehouse_dialect
from fixtures.auth import service_token
from fixtures.engine_db import profile_block
from fixtures.hash_contract import golden_sql


def test_golden_canonical_hash_and_session_timezone(sql_world):
    w = sql_world
    dialect = warehouse_dialect(w.config)
    expression = golden_sql(dialect)
    payload = (
        "NV0:V5:a|b:cV2:é😀V26:2020-01-02T03:04:05.123456"
        "V26:2020-01-02T03:04:05.123456V7:12.3400V5:falseV10:2020-01-02"
    )
    expected = hashlib.md5(payload.encode()).hexdigest()
    with w.warehouse.connect() as conn:
        assert conn.execute(text(f"SELECT {expression}")).scalar_one() == expected
        conn.execute(
            text(
                "SET TIME ZONE 'Asia/Kolkata'"
                if w.kind == "trino_iceberg"
                else "SET TimeZone = 'Asia/Kolkata'"
            )
        )
        assert conn.execute(text(f"SELECT {expression}")).scalar_one() == expected


def test_null_empty_and_separator_values_have_distinct_hashes(sql_world):
    w = sql_world
    dialect = warehouse_dialect(w.config)
    values = [["NULL", "'x'"], ["''", "'x'"], ["'a|b'", "'c'"], ["'a'", "'b|c'"]]
    hashes = [w.rows(f"SELECT {dialect.hash_expression(row)}")[0][0] for row in values]
    assert len(set(hashes)) == len(hashes)


def test_unicode_composed_and_decomposed_have_distinct_hashes_and_update_on_merge(sql_world):
    """Composed vs decomposed Unicode forms hash distinctly and trigger an SCD1 update."""
    w = sql_world
    dialect = warehouse_dialect(w.config)
    composed = "\u00e9"
    decomposed = "e\u0301"
    expected_composed = hashlib.md5(f"V{len(composed)}:{composed}".encode()).hexdigest()
    expected_decomposed = hashlib.md5(f"V{len(decomposed)}:{decomposed}".encode()).hexdigest()
    assert expected_composed != expected_decomposed

    got_composed = w.rows(f"SELECT {dialect.hash_expression([repr(composed)])}")[0][0]
    got_decomposed = w.rows(f"SELECT {dialect.hash_expression([repr(decomposed)])}")[0][0]
    assert (got_composed, got_decomposed) == (expected_composed, expected_decomposed)

    first_sql = f"SELECT 1 AS id, CAST('{composed}' AS VARCHAR(20)) AS name"
    w.setup("unicode_people", first_sql, SqlAction.SCD1_MERGE)
    base = {
        "SQL_ACTION": SqlAction.SCD1_MERGE,
        "TARGET_OBJECT": "unicode_people",
        "MERGE_KEY": "id",
        "MERGE_COMPARE_COLUMNS": "name",
    }
    first = w.run("merge_unicode", SELECT_QUERY=first_sql, **base)
    assert first.insert_count == 1
    second = w.run(
        "merge_unicode",
        SELECT_QUERY=f"SELECT 1 AS id, CAST('{decomposed}' AS VARCHAR(20)) AS name",
        **base,
    )
    assert second.update_count == 1
    row = w.rows(f"SELECT id, name, EC_ROW_HASH FROM {w.name('unicode_people')}")[0]
    assert (row[0], row[1], row[2]) == (1, decomposed, expected_decomposed)


@pytest.mark.parametrize("kind", ["SCD1_MERGE", "SCD2_MERGE"])
def test_rehash_upgrades_every_row_then_unchanged_merge_does_nothing(sql_world, kind):
    w = sql_world
    source = "SELECT 1 AS id, CAST('old' AS VARCHAR(20)) AS name"
    w.setup("people", source, kind)
    params = {
        "SQL_ACTION": kind,
        "TARGET_OBJECT": "people",
        "MERGE_KEY": "id",
        "MERGE_COMPARE_COLUMNS": "name",
        "SELECT_QUERY": source,
    }
    w.run("merge", **params)
    if kind == "SCD2_MERGE":
        w.run("merge", **{**params, "SELECT_QUERY": source.replace("'old'", "'new'")})
    w.execute(f"UPDATE {w.name('people')} SET EC_ROW_HASH = 'legacy'")
    with selected_project(1), w.engine_db.begin() as conn:
        clear_hash_version(conn, w.name("people"))
    before = w.rows(f"SELECT * FROM {w.name('people')} ORDER BY EC_ROW_ID")
    with pytest.raises(HandlerError, match="rehash --target"):
        w.run("merge", **params)
    dry = rehash(w.engine_db, w.config, f"{w.schema}.people", dry_run=True)
    assert dry.rows == len(before) and dry.sql.startswith(("MERGE INTO ", "UPDATE "))
    assert w.rows(f"SELECT * FROM {w.name('people')} ORDER BY EC_ROW_ID") == before
    with w.engine_db.connect() as conn, selected_project(1):
        assert fetch_hash_version(conn, w.name("people")) is None
    result = rehash(w.engine_db, w.config, f"{w.schema}.people")
    assert result.rows == len(before)
    with w.engine_db.connect() as conn, selected_project(1):
        assert fetch_hash_version(conn, w.name("people")) == 2
    after = w.rows(f"SELECT * FROM {w.name('people')} ORDER BY EC_ROW_ID")
    names = w.columns("people")
    retained = [
        i for i, name in enumerate(names) if name not in {"ec_row_hash", "ec_protection_request_id"}
    ]
    assert [tuple(row[i] for i in retained) for row in before] == [
        tuple(row[i] for i in retained) for row in after
    ]
    assert all(row[names.index("ec_row_hash")] != "legacy" for row in after)
    unchanged = w.run(
        "merge",
        **{
            **params,
            "SELECT_QUERY": source.replace("'old'", "'new'") if kind == "SCD2_MERGE" else source,
        },
    )
    assert unchanged.insert_count == 0 and unchanged.update_count == 0


def test_floating_compare_columns_are_refused_before_target_writes(sql_world):
    w = sql_world
    source = "SELECT 1 AS id, CAST(1.25 AS DOUBLE PRECISION) AS amount"
    w.setup("floating", source, "SCD1_MERGE")
    with pytest.raises(HandlerError, match="floats have no stable text form; cast to DECIMAL"):
        w.run(
            "merge_float",
            SQL_ACTION="SCD1_MERGE",
            TARGET_OBJECT="floating",
            SELECT_QUERY=source,
            MERGE_KEY="id",
            MERGE_COMPARE_COLUMNS="amount",
        )
    assert w.rows(f"SELECT COUNT(*) FROM {w.name('floating')}") == [(0,)]


def test_missing_or_ambiguous_rehash_contract_is_refused(sql_world):
    w = sql_world
    with pytest.raises(HandlerError, match="one common ordered"):
        rehash(w.engine_db, w.config, f"{w.schema}.absent", dry_run=True)
    w.setup("ambiguous", "SELECT 1 AS id, 'x' AS name, 'y' AS city", "SCD1_MERGE")
    for code, compare in [("first", "name"), ("second", "city")]:
        w.task(
            code,
            SQL_ACTION="SCD1_MERGE",
            TARGET_OBJECT="ambiguous",
            SELECT_QUERY="SELECT 1 AS id, 'x' AS name, 'y' AS city",
            MERGE_KEY="id",
            MERGE_COMPARE_COLUMNS=compare,
        )
    with pytest.raises(HandlerError, match="one common ordered"):
        rehash(w.engine_db, w.config, f"{w.schema}.ambiguous")


def test_rehash_command_validates_dry_run_then_upgrades(sql_world, capsys, monkeypatch):
    monkeypatch.setenv("ETL_CRAFT_TOKEN", service_token(sql_world.engine_db))
    import yaml

    from etl_craft.cli import main

    w = sql_world
    source = "SELECT 1 AS id, 'x' AS name"
    w.setup("cli_hash", source, "SCD1_MERGE")
    w.run(
        "merge_cli",
        SQL_ACTION="SCD1_MERGE",
        TARGET_OBJECT="cli_hash",
        SELECT_QUERY=source,
        MERGE_KEY="id",
        MERGE_COMPARE_COLUMNS="name",
    )
    profile = w.config.warehouse
    fields = profile_block(profile, profile.schema)
    raw = {
        "Secrets": {"Source_type": "ENVIRONMENT"},
        "Orchestration": {"Project": "default"},
        "Engine": {
            "dev": {"Jdbc_url": f"jdbc:sqlite:{w.engine_db.url.database}", "Schema": "main"}
        },
        "Warehouse": {
            "Name": {
                "duckdb": "DuckDB",
                "duckdb_iceberg": "DuckDB",
                "postgres": "Postgres",
                "trino_iceberg": "Trino",
            }[w.kind],
            "Table_format": str(w.config.warehouse_table_format),
            "dev": fields,
        },
        "Privacy": {"Hmac_secret": w.config.privacy_hmac_secret},
    }
    path = w.config.config_path
    path.write_text(yaml.safe_dump(raw, sort_keys=False))
    args = ["rehash", "--config", str(path), "--target", f"{w.schema}.cli_hash"]
    assert main([*args, "--dry-run"]) == 0
    assert "would rehash 1 row(s)" in capsys.readouterr().out
    assert main(args) == 0
    assert "rehashed 1 row(s)" in capsys.readouterr().out


@pytest.mark.parametrize("kind", [SqlAction.SCD1_MERGE, SqlAction.SCD2_MERGE])
def test_correcting_repeated_compare_columns_rehashes_without_changing_business_rows(
    sql_world, kind
):
    w = sql_world
    source = (
        "SELECT 1 AS id, CAST('Ann' AS VARCHAR(20)) AS name, CAST('Boston' AS VARCHAR(20)) AS city"
    )
    w.setup("people", source, kind)
    params = {
        "SQL_ACTION": kind,
        "TARGET_OBJECT": "people",
        "SELECT_QUERY": source,
        "MERGE_KEY": "id",
        "MERGE_COMPARE_COLUMNS": "city|name",
    }
    w.run("merge", **params)
    original = w.rows(f"SELECT * FROM {w.name('people')} ORDER BY EC_ROW_ID")
    unchanged = w.run("merge", **params)
    assert unchanged.insert_count == 0 and unchanged.update_count == 0
    assert w.rows(f"SELECT * FROM {w.name('people')} ORDER BY EC_ROW_ID") == original
    with w.engine_db.connect() as conn:
        stored = fetch_task_parameters(conn, w.tasks["merge"])
        assert stored["MERGE_KEY"] == "id"
        assert stored["MERGE_COMPARE_COLUMNS"] == "city|name"
    duplicate = w.task("merge", **(params | {"MERGE_COMPARE_COLUMNS": "city|name|name"}))
    expression = warehouse_dialect(w.config).hash_expression(["city", "name", "name"])
    w.execute(f"UPDATE {w.name('people')} SET EC_ROW_HASH={expression}")
    legacy = w.rows(f"SELECT * FROM {w.name('people')} ORDER BY EC_ROW_ID")
    with pytest.raises(HandlerError, match=r"MERGE_COMPARE_COLUMNS=.*repeats column 'name'"):
        sql.run(duplicate, w.engine_db)
    assert w.rows(f"SELECT * FROM {w.name('people')} ORDER BY EC_ROW_ID") == legacy
    w.task("merge", **params)
    dry = rehash(w.engine_db, w.config, f"{w.schema}.people", dry_run=True)
    assert dry.rows == 1
    assert w.rows(f"SELECT * FROM {w.name('people')} ORDER BY EC_ROW_ID") == legacy
    rehash(w.engine_db, w.config, f"{w.schema}.people")
    names = w.columns("people")
    stamp = names.index("ec_protection_request_id")
    upgraded = w.rows(f"SELECT * FROM {w.name('people')} ORDER BY EC_ROW_ID")
    assert [r[:stamp] + r[stamp + 1 :] for r in upgraded] == [
        r[:stamp] + r[stamp + 1 :] for r in original
    ]
    repaired = w.run("merge", **params)
    assert repaired.insert_count == 0 and repaired.update_count == 0
    assert w.rows(f"SELECT * FROM {w.name('people')} ORDER BY EC_ROW_ID") == upgraded
