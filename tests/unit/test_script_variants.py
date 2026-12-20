"""A task names one SQL file; each warehouse runs that file's variant for it, or the file."""

import pytest

from etl_craft.config.project import script_variant
from etl_craft.core.errors import MetadataError

pytestmark = pytest.mark.unit

BASE = "sql_scripts/ops/maintenance.sql"
TRINO = "sql_scripts/ops/maintenance.trino_iceberg.sql"
POSTGRES = "sql_scripts/ops/maintenance.postgres.sql"


def choose(files, key="trino_iceberg", name=BASE):
    return script_variant(name, files, lambda: key)


def test_each_warehouse_runs_its_variant_or_the_base_file():
    files = (BASE, TRINO, POSTGRES, "sql_scripts/other/maintenance.duckdb.sql")
    assert choose(files, "trino_iceberg") == TRINO
    assert choose(files, "postgres") == POSTGRES
    assert choose(files, "duckdb") == BASE


def test_a_file_without_variants_never_asks_for_the_warehouse():
    def unknown():
        raise AssertionError("the warehouse is asked only when variants exist")

    files = (BASE, "sql_scripts/ops/maintenance.v2.sql", "sql_scripts/ops/maintenance.a.b.sql")
    assert script_variant(BASE, files, unknown) == BASE


def test_variants_without_one_for_this_warehouse_and_no_base_file_refuse():
    with pytest.raises(
        MetadataError,
        match=r"SCRIPT_FILE='sql_scripts/ops/maintenance.sql': no SQL for warehouse duckdb; "
        r"found .*maintenance.postgres.sql, .*maintenance.trino_iceberg.sql and no base file; "
        r"add sql_scripts/ops/maintenance.duckdb.sql or sql_scripts/ops/maintenance.sql",
    ):
        choose((TRINO, POSTGRES), "duckdb")


def test_a_task_naming_a_variant_is_refused():
    with pytest.raises(
        MetadataError,
        match=r"names the trino_iceberg variant of sql_scripts/ops/maintenance.sql; expected "
        r"the base file name; set SCRIPT_FILE='sql_scripts/ops/maintenance.sql'",
    ):
        choose((BASE, TRINO), name=TRINO)


def test_a_misspelled_variant_key_is_refused_before_it_can_be_skipped():
    with pytest.raises(
        MetadataError,
        match=r"variant sql_scripts/ops/maintenance.trino.sql names warehouse 'trino'; "
        r"expected one of .*trino_iceberg.* \(did you mean trino_iceberg\?\); rename the file",
    ):
        choose((BASE, "sql_scripts/ops/maintenance.trino.sql"), "postgres")
