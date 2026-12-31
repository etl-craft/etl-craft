"""``validate`` findings on what a generic warehouse, reached with standard SQL only, cannot do."""

from __future__ import annotations

from sqlalchemy.engine import Connection

from etl_craft.config.targets import active_catalog
from etl_craft.core.enums import Handler, SqlAction
from etl_craft.core.text import qualify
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
    if (
        context.handler in {Handler.BUSINESS_RULES, Handler.SQL_SCRIPT}
        or (context.handler == Handler.PYTHON and target)
        or (context.handler == Handler.EVENT_WAIT and params.get("EVENT_SQL"))
    ):
        used = {
            Handler.PYTHON: f"landing rows into TARGET_OBJECT={target}",
            Handler.EVENT_WAIT: "EVENT_SQL",
        }.get(Handler(context.handler), f"HANDLER={context.handler}")
        return [
            (
                True,
                f"{used} is not available on a generic warehouse, which takes managed SQL tasks "
                "(HANDLER=SQL) only; use one, or a supported warehouse",
            )
        ]
    if context.handler != Handler.SQL or not target:
        return []
    found = []
    catalog = active_catalog(config)
    full = qualify(target, catalog).lower()
    if full.split(".")[0] != catalog.lower():
        found.append(
            f"TARGET_OBJECT={target} names another database; a generic warehouse writes only to "
            f"the one its Jdbc_url names ({catalog}): write it as schema.table"
        )
    if rules := fetch_load_rules(conn, context.task_id):
        found.append(
            f"load_rules.csv has {len(rules)} active rule(s) for this task, which a generic "
            "warehouse does not apply; set their ACTIVE_FLAG to N"
        )
    if (params.get("SQL_ACTION") or "").strip().upper() in CONTRACT_WRITERS and not any(
        qualify(column.table_name, catalog).lower() == full for column in fetch_source_columns(conn)
    ):
        found.append(
            f"{target} has no active columns in columns.csv; a generic warehouse checks every "
            "target against them: declare its columns (COLUMN_NAME, DATA_TYPE, COLUMN_POSITION)"
        )
    return [(True, message) for message in found]
