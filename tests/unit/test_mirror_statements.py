"""Mirror writes: few statements per limit, keys compared as typed, one type for a timestamp."""

from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.types import DateTime, String

from etl_craft.dialects.engine.postgres import PostgresEngineDialect
from etl_craft.dialects.engine.sqlite import SqliteEngineDialect
from etl_craft.dialects.warehouse import all_dialects, for_key
from etl_craft.dialects.warehouse.cloning import write_rows
from etl_craft.dialects.warehouse.copying import STATEMENT_BYTES, value_bytes
from etl_craft.dialects.warehouse.metadata import same_type
from etl_craft.services.cloning import mirror_type

pytestmark = pytest.mark.unit

NAMES = [f"C{index}" for index in range(12)]


class Recorder:
    def __init__(self) -> None:
        self.statements: list[dict[str, object]] = []

    def execute(self, statement: object, params: dict[str, object]) -> None:
        self.statements.append(params)


def written(dialect: str, rows: list[tuple[object, ...]]) -> list[dict[str, object]]:
    recorder = Recorder()
    conn: Any = recorder
    write_rows(conn, "m.t", NAMES, rows, for_key(dialect).bound_values)
    assert sum(len(params) for params in recorder.statements) == len(rows) * len(NAMES)
    return recorder.statements


def test_trino_mirrors_a_batch_in_few_iceberg_commits():
    rows = [tuple(range(12)) for _ in range(1000)]
    assert len(written("trino_iceberg", rows)) <= 4


def test_databricks_keeps_each_statement_within_its_parameter_cap():
    rows = [tuple(range(12)) for _ in range(1000)]
    assert max(len(params) for params in written("databricks", rows)) <= 256


def test_long_text_splits_statements_by_bytes():
    rows = [("x" * 20_000, *range(11)) for _ in range(100)]
    for params in written("trino_iceberg", rows):
        values = list(params.values())
        chunk = [tuple(values[i : i + 12]) for i in range(0, len(values), 12)]
        assert len(chunk) == 1 or sum(value_bytes(row) for row in chunk) <= STATEMENT_BYTES


def test_postgres_compares_timestamp_change_keys_as_instants():
    recorded = "2026-12-06T16:55:29.123456+00:00"
    assert PostgresEngineDialect().clone_key_value(recorded, DateTime(timezone=True)) == (
        datetime(2026, 12, 6, 16, 55, 29, 123456, tzinfo=UTC)
    )
    assert PostgresEngineDialect().clone_key_value("p", String()) == "p"
    assert SqliteEngineDialect().clone_key_value(recorded, DateTime()) == recorded


@pytest.mark.parametrize("dialect", all_dialects(), ids=lambda dialect: dialect.spec.key)
def test_one_declared_type_describes_a_copied_timestamp_on_every_warehouse(dialect):
    copied = mirror_type(DateTime(timezone=True), dialect)
    declared = dialect.evolution_column_type("TIMESTAMP(6) WITH TIME ZONE")
    assert same_type(declared, copied, dialect.sqlglot_dialect)
