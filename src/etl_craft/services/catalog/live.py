"""A catalog table's live warehouse definition and comment, read when the catalog is built.

The DDL is the warehouse's own (see ``WarehouseDialect.live_definition``), never generated from
the contract, so a manual change after ``SETUP_TABLE`` shows on the table page.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.core.enums_catalog import WarehouseFindingKind
from etl_craft.core.errors import EtlCraftError
from etl_craft.dialects.warehouse import WarehouseDialect

if TYPE_CHECKING:
    from etl_craft.services.catalog.collect import Catalog, TableAsset

logger = logging.getLogger(__name__)

REBUILD = "etl-craft generate-docs --with-warehouse"
"""The command that builds the catalog with live warehouse reads."""


def warehouse_comment(row: dict[str, object]) -> str | None:
    """Return a column's comment from its information_schema row, where the warehouse has one."""
    for key in ("comment", "column_comment", "remarks"):
        value = row.get(key)
        if value:
            return str(value)
    return None


HIDDEN = "the live definition is not shown in this environment"
"""Why a page has no DDL when the profile's ``Docs_site.Show_definition`` is off."""


CODE_HIDDEN = "its SQL and script are not shown in this environment"
"""Why a task page has no code when the profile's ``Docs_site.Show_definition`` is off."""


def code_problem(catalog: Catalog, label: str) -> str | None:
    """Say why a task page shows no SQL or script, naming the task and the remedy; else None."""
    if catalog.show_definition:
        return None
    return (
        f"{label}: {CODE_HIDDEN}; set Show_definition: true under Docs_site for this profile in "
        "craft-connector.yml to show it"
    )


def read_definition(
    dialect: WarehouseDialect, conn: Connection, table: TableAsset, target: str, *, ddl: bool
) -> None:
    """Give a deployed table its comments and, where ``ddl`` allows, its live DDL.

    A refused read records the reason; with ``ddl`` off the DDL is never read.
    """
    if ddl:
        _read_grants(dialect, conn, table, target)
    try:
        if ddl:
            table.ddl = dialect.live_definition(conn, target, table.warehouse_kind)
        else:
            table.ddl_problem = (
                f"{table.label}: {HIDDEN}; set Show_definition: true under Docs_site for this "
                "profile in craft-connector.yml to show it"
            )
        table.warehouse_comment = dialect.table_comment(conn, target)
        for name, comment in dialect.column_comments(conn, target).items():
            if name in table.columns and not table.columns[name].comment:
                table.columns[name].comment = comment
    except (SQLAlchemyError, EtlCraftError) as error:
        logger.warning("could not read the definition of %s: %s", target, error)
        table.ddl_problem = (
            f"{table.label}: the warehouse did not return its definition "
            f"({_first_line(error)}); grant the warehouse user permission "
            f"to read the definition of {target}, then run {REBUILD}"
        )


def _read_grants(
    dialect: WarehouseDialect, conn: Connection, table: TableAsset, target: str
) -> None:
    try:
        table.grants = dialect.live_grants(conn, target)
    except (SQLAlchemyError, EtlCraftError) as error:
        logger.warning("could not read the grants of %s: %s", target, error)
        table.grants_problem = (
            f"{table.label}: the warehouse did not list its grants ({_first_line(error)}); "
            f"grant the warehouse user permission to read the privileges on {target}, then run "
            f"{REBUILD}"
        )
        return
    if table.grants is None:
        table.grants_problem = f"{table.label}: this warehouse has no table grants"


def _first_line(error: Exception) -> str:
    found = str(getattr(error, "orig", None) or error).strip().splitlines()
    return found[0] if found else type(error).__name__


def definition_problem(table: TableAsset) -> str | None:
    """Say why a table page has no live DDL, naming the table and the remedy."""
    if table.ddl is not None:
        return None
    if table.ddl_problem:
        return table.ddl_problem
    if table.warehouse_checked:
        return (
            f"{table.label} is not deployed in the warehouse; run the task that creates it "
            f"(SETUP_TABLE or CREATE_TABLE), then run {REBUILD}"
        )
    unavailable = [
        f.message for f in table.warehouse_findings if f.kind == WarehouseFindingKind.UNAVAILABLE
    ]
    if unavailable:
        return f"{table.label}: {unavailable[0]}"
    return f"{table.label}: this catalog was built without reading the warehouse; run {REBUILD}"
