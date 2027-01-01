"""The generic warehouse: its address, its refusals and the check before it is trusted."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.dialects import mysql

from etl_craft.config import ConnectionProfile, ConnectorConfig, SourceConfig
from etl_craft.config.auth import warehouse_spec
from etl_craft.config.targets import parse_warehouse_url
from etl_craft.core.errors import ConfigurationError
from etl_craft.dialects.warehouse.generic import _cast
from etl_craft.dialects.warehouse.registry import resolve
from etl_craft.dialects.warehouse.standard_rules import VALUE
from etl_craft.warehouse.connection import build_warehouse_engine

pytestmark = pytest.mark.unit


def test_server_address() -> None:
    """The SQLAlchemy name is what connects; the dialect stays generic."""
    url = parse_warehouse_url("jdbc:generic:mysql+pymysql://db.test:3306/sales?charset=utf8mb4")
    assert (url.dialect, url.drivername) == ("generic", "mysql+pymysql")
    assert (url.host, url.port, url.database, url.catalog) == ("db.test", 3306, "sales", "sales")
    assert url.query == {"charset": "utf8mb4"}


def test_file_address() -> None:
    """A database in a file has no host, and its catalog is the file's name."""
    url = parse_warehouse_url("jdbc:generic:duckdb:////data/dwh.duckdb")
    assert (url.host, url.database, url.catalog) == (None, "/data/dwh.duckdb", "dwh")


@pytest.mark.parametrize(
    "address",
    [
        "jdbc:generic:mysql+pymysql://etl:hunter2@db.test:3306/sales",
        "jdbc:generic:mysql://etl:hunter2@db.test/sales",
        "jdbc:generic://db.test/hunter2",
        "jdbc:generic:mysql://db.test",
    ],
)
def test_malformed_address_is_refused_without_repeating_it(address: str) -> None:
    """The refusal shows the expected form and never the password in the address."""
    with pytest.raises(ConfigurationError, match="expected jdbc:generic:<SQLAlchemy name>") as got:
        parse_warehouse_url(address)
    assert "hunter2" not in str(got.value)


def test_unknown_database_names_the_generic_form() -> None:
    """A database is never assumed to be generic; the refusal says how to ask for it."""
    with pytest.raises(ConfigurationError, match="write Jdbc_url as jdbc:generic:<SQLAlchemy"):
        warehouse_spec("mysql+pymysql", "NATIVE")


def test_a_cast_leaves_out_the_collation_of_its_column() -> None:
    """MySQL refuses a COLLATE inside CAST; the column itself still has it."""
    kind = mysql.VARCHAR(30, collation="utf8mb4_0900_bin")
    assert _cast(kind, mysql.dialect()) == f"CAST({VALUE} AS CHAR(30))"


def test_iceberg_is_refused() -> None:
    """Standard SQL has no Iceberg tables."""
    with pytest.raises(ConfigurationError, match="generic warehouse has native tables only"):
        warehouse_spec("generic", "ICEBERG")


def test_check_accepts_a_database_that_keeps_its_promises(tmp_path: Path) -> None:
    """The check passes and leaves no table behind."""
    engine = create_engine(f"duckdb:///{tmp_path / 'dwh.duckdb'}")
    dialect = resolve("generic", "NATIVE")
    assert dialect.unsuitable(engine, "main") is None
    with engine.connect() as conn:
        assert dialect.schema_exists(conn, "dwh", "MAIN")
        assert not dialect.schema_exists(conn, "dwh", "nowhere")
        left = conn.exec_driver_sql("SELECT COUNT(*) FROM duckdb_tables()").scalar_one()
    assert left == 0
    engine.dispose()


def test_check_refuses_a_database_that_stores_text_as_a_number(tmp_path: Path) -> None:
    """SQLite puts any text into an INTEGER column, which would hide bad values."""
    engine = create_engine(f"sqlite:///{tmp_path / 'dwh.db'}")
    problem = resolve("generic", "NATIVE").unsuitable(engine, "main")
    assert problem is not None
    assert "went into an INTEGER column without an error" in problem
    engine.dispose()


def test_a_missing_sqlalchemy_dialect_is_named() -> None:
    """The refusal names the dialect the address asks for and says to install it."""
    config = ConnectorConfig(
        source=SourceConfig(type="environment"),
        engine=ConnectionProfile("ENGINE", "dev", "jdbc:sqlite:e.db", "", "NONE"),
        warehouse=ConnectionProfile(
            "WAREHOUSE", "dev", "jdbc:generic:nosuchdb://db.test/sales", "", "NONE", schema="ods"
        ),
    )
    with pytest.raises(ConfigurationError, match="'nosuchdb', which cannot be loaded here"):
        build_warehouse_engine(config)
