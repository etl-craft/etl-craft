"""A contract in the types every warehouse takes, shared by local and live-cloud tests."""

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from etl_craft.core.enums import GapAttribute, GapState
from etl_craft.core.text import qualify
from etl_craft.core.time import as_utc
from etl_craft.services.catalog.collect import build_catalog
from etl_craft.services.catalog.gaps import gap_snapshot
from etl_craft.services.validate import validate
from etl_craft.warehouse.connection import warehouse_dialect
from fixtures.landing import landing_script
from fixtures.metadata import add_source_column

PORTABLE = {
    "id": "BIGINT",
    "lines": "INTEGER",
    "name": "VARCHAR",
    "code": "VARCHAR(30)",
    "amount": "DECIMAL(38,10)",
    "paid": "BOOLEAN",
    "due": "DATE",
    "seen_at": "TIMESTAMP(6) WITH TIME ZONE",
    "local_at": "TIMESTAMP(6)",
}
LANDED = {
    "id": 1,
    "lines": 2,
    "name": "Ada é",
    "code": "A-1",
    "amount": Decimal("12.3400000000"),
    "paid": True,
    "due": date(2026, 12, 26),
    "seen_at": datetime(2026, 12, 26, 10, 30, 0, 123456, timezone(timedelta(hours=5.5))),
    "local_at": datetime(2026, 12, 26, 5, 0, 0, 654321),
}
AS_TEXT = {
    **{name: str(value) for name, value in LANDED.items()},
    "seen_at": "2026-12-26T10:30:00.123456+05:30",
    "local_at": "2026-12-26T05:00:00.654321",
}


def check_declared_types(w, table):
    """SETUP_TABLE creates every portable type without drift or a gap, and every load fits them."""
    target = qualify(f"{w.schema}.{table}", w.catalog).lower()
    with w.engine_db.begin() as conn:
        for position, (name, kind) in enumerate(PORTABLE.items(), 1):
            add_source_column(conn, target, name, kind, position)
    w.run(f"setup_{table}", SQL_ACTION="SETUP_TABLE", TARGET_OBJECT=table, SETUP_FOR="append_table")
    drift = [
        finding.message
        for finding in validate(w.engine_db, w.config).findings
        if "schema drift" in finding.message
    ]
    assert not drift, drift
    types = {
        record.column: record
        for record in gap_snapshot(
            build_catalog(w.engine_db, w.config, with_warehouse=True)
        ).records
        if record.table.endswith(f".{table}") and record.attribute == GapAttribute.TYPE
    }
    assert types.keys() >= PORTABLE.keys()
    assert all(record.state == GapState.MATCH for record in types.values()), types
    script, _ = landing_script(w, table)
    for name in ("replaced", LANDED["name"]):
        assert script.replace_landing(iter([{**LANDED, "name": name}])) == 1
    _check_rows(w, table)
    text_type = warehouse_dialect(w.config).string_type
    w.run(
        f"load_{table}",
        SQL_ACTION="APPEND_TABLE",
        TARGET_OBJECT=table,
        SELECT_QUERY="SELECT "
        + ", ".join(f"CAST('{value}' AS {text_type}) AS {name}" for name, value in AS_TEXT.items()),
    )
    _check_rows(w, table, copies=2)


def _check_rows(w, table, copies=1):
    rows = w.rows(f"SELECT {', '.join(PORTABLE)} FROM {w.name(table)}")
    assert [[_instant(value) for value in row] for row in rows] == [
        [_instant(value) for value in LANDED.values()]
    ] * copies


def _instant(value):
    return as_utc(value) if isinstance(value, datetime) else value
