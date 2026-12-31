"""The warehouse state validate compares, read once and outside any Engine DB write transaction.

``deploy`` reads it before its config transaction opens, so a slow warehouse holds no Engine DB
lock and no run admission. ``validate`` and ``reparse`` read it inside their own snapshot.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.config import ConnectorConfig
from etl_craft.core.errors import EtlCraftError
from etl_craft.engine.repository.source_columns import (
    SourceColumn,
    definition_problem,
    fetch_source_columns,
)
from etl_craft.handlers.resources import LocalLocker
from etl_craft.services.erasure import problems_on
from etl_craft.services.lineage import dialect_and_catalog, table_name
from etl_craft.services.seeds import Seed, cast_problems
from etl_craft.services.source_columns import (
    drift,
    engine_written_tables,
    seed_columns,
    warehouse_columns,
)
from etl_craft.warehouse.connection import open_warehouse, warehouse_dialect


@dataclass(frozen=True)
class WarehouseImage:
    """Each compared table's warehouse columns and the other warehouse checks' problems."""

    columns: dict[str, list[SourceColumn]]
    unreachable: str | None
    casts: tuple[tuple[str, str], ...]
    erasure: tuple[str, ...]


def declared_tables(conn: Connection, config: ConnectorConfig) -> dict[str, list[SourceColumn]]:
    """Group the valid active source definitions by their qualified table name."""
    dialect, catalog = dialect_and_catalog(config)
    grouped: dict[str, list[SourceColumn]] = {}
    for column in fetch_source_columns(conn):
        if definition_problem(column, dialect) is None:
            grouped.setdefault(table_name(column.table_name.split("."), catalog), []).append(column)
    return grouped


def file_tables(config: ConnectorConfig, keys: Iterable[tuple[object, ...]]) -> set[str]:
    """Qualify ``columns.csv`` keys (catalog, schema, table, column) as ``declared_tables`` does."""
    _, catalog = dialect_and_catalog(config)
    return {table_name([str(part) for part in key[:3] if part], catalog) for key in keys}


def read_image(
    conn: Connection,
    engine: Engine,
    config: ConnectorConfig,
    tables: Iterable[str],
    seeds: tuple[Seed, ...],
    loading: tuple[Seed, ...] = (),
) -> WarehouseImage:
    """Read ``tables`` and run the seed-cast and erasure checks; ``conn`` names erasure entries.

    The tables of ``loading`` seeds are skipped: they are compared with the seeds' own columns.
    """
    columns: dict[str, list[SourceColumn]] = {}
    unreachable = None
    _, catalog = dialect_and_catalog(config)
    wanted = sorted(set(tables) - set(seed_columns(loading, catalog, str)))
    if config.warehouse is not None and wanted:
        try:
            with (
                open_warehouse(config, LocalLocker(engine, config), standard_sql=True) as warehouse,
                warehouse.connect() as warehouse_conn,
            ):
                columns = {t: warehouse_columns(warehouse_conn, config, t) for t in wanted}
        except (EtlCraftError, SQLAlchemyError) as error:
            unreachable = str(error)
    return WarehouseImage(
        columns,
        unreachable,
        tuple(cast_problems(engine, config, seeds)),
        tuple(problems_on(conn, engine, config, check_coverage=False)),
    )


def drift_problems(
    conn: Connection,
    config: ConnectorConfig,
    grouped: dict[str, list[SourceColumn]],
    image: WarehouseImage,
    seeds: tuple[Seed, ...],
    loading: tuple[Seed, ...],
) -> list[tuple[str, str]]:
    """Compare each declared table with the image, or a loading seed with its own columns."""
    dialect, catalog = dialect_and_catalog(config)
    written = engine_written_tables(conn, catalog, seeds)
    warehouse = warehouse_dialect(config)
    stored, standard_sql = warehouse.evolution_column_type, warehouse.standard_sql
    seeded = seed_columns(loading, catalog, stored)
    problems = []
    for table, declared in grouped.items():
        # Compare with the type the warehouse stores for the declared one.
        columns = [replace(c, data_type=stored(c.data_type)) for c in declared]
        found = seeded.get(table, image.columns.get(table))
        if found is None:
            problems.append((
                f"source {table}",
                "declared after this deploy read the warehouse; deploy again",
            ))  # fmt: skip
            continue
        if standard_sql:
            # Only the database can say how it stores a type; each task compares them there.
            kinds = {c.column_name.lower(): c.data_type for c in columns}
            found = [
                replace(c, data_type=kinds.get(c.column_name.lower(), c.data_type)) for c in found
            ]
        for message in drift(columns, found, dialect, engine_written=table in written):
            problems.append((f"source {table}", f"schema drift: {message}"))
    return problems
