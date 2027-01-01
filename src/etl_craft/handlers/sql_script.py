"""Unmanaged SQL files, executed in order using the warehouse's native autocommit."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.engine.interfaces import DBAPICursor
from sqlalchemy.pool import PoolProxiedConnection

from etl_craft.config import ConnectorConfig
from etl_craft.config.project import sql_script
from etl_craft.core.enums import Handler, SqlAction
from etl_craft.core.error_anchors import error_fields
from etl_craft.core.errors import HandlerError, SqlGuardError
from etl_craft.core.faults import fault_point
from etl_craft.core.redaction import mask_text
from etl_craft.core.task_parameter_specs import handler_parameter_names
from etl_craft.core.text import split_statements, sql_parts
from etl_craft.dialects.failure_evidence import classify
from etl_craft.engine.task_store import TaskStore
from etl_craft.handlers.lineage import dialect_and_catalog, script_write_targets, table_name
from etl_craft.handlers.python_scripts import parse_input_params
from etl_craft.handlers.registry import HandlerResult, TaskContext, task_store
from etl_craft.warehouse.connection import open_warehouse, warehouse_dialect

logger = logging.getLogger(__name__)
# Statement audit must survive the caller's verbosity setting.
logger.setLevel(logging.INFO)
PARAMETERS = handler_parameter_names(Handler.SQL_SCRIPT)
CONTEXT_INPUTS = frozenset({"pipeline_id", "pipeline_run_id", "task_run_id", "run_date"})


@dataclass(frozen=True)
class Script:
    """A checked script and its bound inputs; values never enter the statement audit."""

    name: str
    statements: tuple[str, ...]
    inputs: Mapping[str, object]


def read_script(context: TaskContext) -> Script:
    """Read and check every statement's binds before executing any of the file."""
    if context.config.warehouse is None:
        raise SqlGuardError("SQL_SCRIPT needs a Warehouse section; configure craft-connector.yml")
    name = (context.task_params.get("SCRIPT_FILE") or "").strip()
    path = sql_script(context.config, name, setting="SCRIPT_FILE")
    try:
        statements = tuple(split_statements(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeError) as error:
        raise SqlGuardError(f"SCRIPT_FILE={name!r}: {error}; save readable UTF-8 SQL") from error
    if not statements:
        raise SqlGuardError(f"SCRIPT_FILE={name!r} contains no statements; add SQL to the file")
    try:
        inputs = parse_input_params(context.task_params.get("INPUT_PARAMS"))
    except HandlerError as error:
        raise SqlGuardError(f"SCRIPT_FILE={name!r}: {error}") from error
    reserved = CONTEXT_INPUTS.intersection(inputs)
    if reserved:
        raise SqlGuardError(
            f"SCRIPT_FILE={name!r}: INPUT_PARAMS overrides {', '.join(sorted(reserved))}; "
            "remove these engine-provided keys"
        )
    inputs.update(
        pipeline_id=context.pipeline_id,
        pipeline_run_id=context.pipeline_run_id,
        task_run_id=context.task_run_id,
        run_date=context.run_date,
    )
    for index, sql in enumerate(statements, 1):
        needed = set(text(bindable_sql(sql)).compile().params)
        missing = needed - inputs.keys()
        if missing:
            raise SqlGuardError(
                f"SCRIPT_FILE={name!r}, statement {index}: missing binds "
                f"{', '.join(sorted(missing))}; supply them in INPUT_PARAMS"
            )
    ran = path.relative_to(context.config.sql_scripts_dir.parent).as_posix()
    return Script(ran, statements, inputs)


def bindable_sql(sql: str) -> str:
    """Keep colons inside quotes and comments literal when SQLAlchemy compiles binds."""
    return "".join(
        part.replace(":", r"\:") if protected else part for part, protected in sql_parts(sql)
    )


def statement_text(sql: str) -> str:
    """Short audit text with connector secrets masked and SQL literals kept as written."""
    return mask_text(" ".join(sql.split()))[:240]


def check_managed_targets(
    script: Script,
    config: ConnectorConfig,
    managed_targets: Iterable[tuple[str, str, str]],
) -> list[str]:
    """Refuse unmanaged SQL_SCRIPT writes to any table owned by a managed SQL task."""
    _, catalog = dialect_and_catalog(config)
    owners: dict[str, tuple[str, str]] = {}
    for target_ref, task_label, action in managed_targets:
        key = table_name(target_ref.split("."), catalog)
        existing = owners.get(key)
        if existing is None or existing[1] in {SqlAction.SETUP_TABLE, SqlAction.DROP_TABLE}:
            owners[key] = (task_label, action)
    refusals: list[str] = []
    for index, sql, written in script_write_targets(script.statements, config):
        owner = owners.get(written)
        if owner is None:
            continue
        task_label, action = owner
        refusals.append(
            f"SQL_SCRIPT {script.name} statement {index} ({statement_text(sql)}) writes managed "
            f"target {written}, owned by managed task {task_label} (SQL_ACTION={action}); "
            "expected managed targets to change only through managed SQL actions; "
            f"use managed SQL_ACTION={action} on {task_label} instead of SQL_SCRIPT "
            "(non-row-writing maintenance like VACUUM, OPTIMIZE, ANALYZE and GRANT stays allowed)"
        )
    return refusals


def run(context: TaskContext, engine_db: Engine | TaskStore) -> HandlerResult:
    """Execute statements on one native session; failure stops the file immediately."""
    script = read_script(context)
    store = task_store(context, engine_db)
    if refusals := check_managed_targets(
        script, context.config, store.state(Handler.SQL_SCRIPT).managed_targets
    ):
        raise SqlGuardError("; ".join(refusals))
    dialect = warehouse_dialect(context.config)
    with open_warehouse(context.config, store, standard_sql=True) as warehouse:
        connection = warehouse.raw_connection()
        try:
            driver = connection.driver_connection
            assert driver is not None
            dialect.script_autocommit(warehouse, driver)
            cursor = connection.cursor()
            try:
                for index, sql in enumerate(script.statements, 1):
                    _execute(cursor, warehouse, script, index, sql)
                    if dialect.standard_sql:
                        _commit(connection, script, index)
            finally:
                cursor.close()
        finally:
            connection.close()
    return HandlerResult(variables={"STATEMENTS": len(script.statements)})


def _commit(connection: PoolProxiedConnection, script: Script, index: int) -> None:
    """Keep a statement's work: autocommit is switched on differently by every driver."""
    try:
        connection.commit()
    except Exception as error:
        # Native-driver boundary: name the statement whose work the database did not keep.
        raise HandlerError(
            f"SQL_SCRIPT {script.name} statement {index} could not be committed: "
            f"{mask_text(str(error))}; correct the file before retrying from statement 1"
        ) from error


def _execute(cursor: DBAPICursor, warehouse: Engine, script: Script, index: int, sql: str) -> None:
    """Record each native driver outcome without logging its bound values."""
    compiled = text(bindable_sql(sql)).compile(dialect=warehouse.dialect)
    values = compiled.construct_params(dict(script.inputs))
    params = (
        tuple(values[key] for key in (compiled.positiontup or ()))
        if compiled.positional
        else values
    )
    short = statement_text(sql)
    started = time.monotonic()
    logger.info("SQL_SCRIPT %s statement %d starting: %s", script.name, index, short)
    try:
        cursor.execute(str(compiled), params) if params else cursor.execute(sql)
        if cursor.description is not None:
            while cursor.fetchmany(1000):
                pass
    except Exception as error:
        # Native-driver boundary: persist the failed step before the child records its outcome.
        detail = mask_text(str(error))
        message = (
            f"SQL_SCRIPT {script.name} statement {index} failed: {short}: {detail}; "
            "correct the file before retrying from statement 1"
        )
        logger.error(
            "%s (%.6fs)",
            message,
            time.monotonic() - started,
            extra=error_fields(
                logger, error, classify(error), step=f"SQL_SCRIPT statement {index}"
            ),
        )
        raise HandlerError(message) from error
    rows = cursor.rowcount
    logger.info(
        "SQL_SCRIPT %s statement %d: %s; rows affected=%s; duration=%.6fs",
        script.name,
        index,
        short,
        rows if rows >= 0 else "unknown",
        time.monotonic() - started,
    )
    fault_point("sql_script.after_statement")
