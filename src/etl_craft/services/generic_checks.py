"""``validate`` findings on what a generic warehouse, reached with standard SQL only, cannot do."""

from __future__ import annotations

from sqlalchemy.engine import Connection

from etl_craft.config.targets import active_catalog
from etl_craft.core.enums import Handler, SqlAction
from etl_craft.core.text import qualify
from etl_craft.dialects.warehouse.standard_rules import rule_problems
from etl_craft.engine.repository.load_rules import fetch_load_rules
from etl_craft.engine.repository.source_columns import fetch_source_columns
from etl_craft.handlers.registry import TaskContext
from etl_craft.warehouse.connection import warehouse_dialect

CONTRACT_WRITERS = frozenset(
    {
        SqlAction.OVERWRITE_TABLE,
        SqlAction.APPEND_TABLE,
        SqlAction.SCD1_MERGE,
        SqlAction.SCD2_MERGE,
    }
)
"""The actions whose target must be declared in columns.csv; SETUP_TABLE has its own check."""


def findings(conn: Connection, context: TaskContext) -> list[tuple[bool, str]]:
    """Return each reason the task cannot run on this project's generic warehouse, if it has one."""
    config, params = context.config, context.task_params
    if config.warehouse is None or not warehouse_dialect(config).standard_sql:
        return []
    target = (params.get("TARGET_OBJECT") or "").strip()
    if context.handler not in {Handler.SQL, Handler.PYTHON} or not target:
        return []
    found = rule_problems(fetch_load_rules(conn, context.task_id))
    catalog = active_catalog(config)
    full = qualify(target, catalog).lower()
    if full.split(".")[0] != catalog.lower():
        found.append(
            f"TARGET_OBJECT={target} names another database; a generic warehouse writes only to "
            f"the one its Jdbc_url names ({catalog}): write it as schema.table"
        )
    if (params.get("SQL_ACTION") or "").strip().upper() in CONTRACT_WRITERS and not any(
        qualify(column.table_name, catalog).lower() == full for column in fetch_source_columns(conn)
    ):
        found.append(
            f"{target} has no active columns in columns.csv; a generic warehouse checks every "
            "target against them: declare its columns (COLUMN_NAME, DATA_TYPE, COLUMN_POSITION)"
        )
    return [(True, message) for message in found]
