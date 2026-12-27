"""A SQL task's parameters, read and checked before anything touches the warehouse.

Every mistake in a task's definition fails the task here with the parameter, its value and the
remedy, so no action ever starts on a half-valid definition.

- ``SQL_ACTION``: one of the nine actions.
- ``TARGET_OBJECT``: ``schema.table``, in the active warehouse profile's database, or
  ``database.schema.table``.
- ``SELECT_QUERY`` or ``SCRIPT_FILE`` (every action but ``DROP_TABLE`` and ``SETUP_TABLE``): the
  read-only SELECT, inline or as a file under ``sql_scripts/``; exactly one of them.
- ``PIPELINE_RUN_ID_SUBSTITUTION``: ``true`` replaces ``$$pipeline_run_id`` with the run id.
- ``PIPELINE_RUN_ID_FILTER``: ``true`` replaces ``$$pipeline_run_id_filter`` with
  ``pipeline_run_id = <id>``, ``SINCE_LAST_SUCCESS`` with the rows of this run and of every run
  since the last successful one; both with ``1=1`` on a FULL refresh.
- ``RUN_DATE_SUBSTITUTION``: ``true`` replaces ``$$run_date`` with the date the run runs as of,
  ``DATE 'YYYY-MM-DD'``: the day it started, or the date of a backfill run.
- ``MERGE_KEY`` (``SCD1_MERGE``, ``SCD2_MERGE``, ``DELETE_ROWS``): ``|``-separated key columns.
- ``MERGE_COMPARE_COLUMNS`` (the merges): ordered ``|``-separated scalar columns hashed into
  version-2 ``HASH_KEY``; floating point is refused, and decimals require a declared scale.
- ``MERGE_DEDUPE_ORDER`` (the merges): ``ORDER BY`` terms choosing the row kept per key.
- ``ALLOW_EMPTY`` (``CREATE_TABLE``, ``OVERWRITE_TABLE``): ``false`` fails the task when the
  SELECT returns no rows, before the target changes; absent or ``true`` replaces it with none.
- ``SCHEMA_EVOLUTION`` (``OVERWRITE_TABLE`` and the merges): ``true`` adds new SELECT columns
  to the target.
- ``PRESERVE_TARGET`` (``SCD1_MERGE``): ``true`` keeps a target value where the source is NULL.
- ``HARD_DELETE`` (``DELETE_ROWS``): ``true`` deletes rows; otherwise they get
  ``DELETE_FLAG='Y'`` and ``ACTIVE_FLAG='N'``; closed versions stay unchanged.
- ``SETUP_FOR`` (``SETUP_TABLE``): the action that writes the table, whose audit columns it
  gets; needed when no other task in the pipeline writes it.
- ``SECURE_VIEW`` (``CREATE_VIEW``): ``true`` creates a secure view where the warehouse has
  them (Snowflake's ``SECURE``, PostgreSQL's ``security_barrier``). A view stores no data, so
  it takes no ``TABLE_FORMAT`` or storage parameter.
- ``REJECT_LIMIT`` (``APPEND_TABLE``, ``OVERWRITE_TABLE`` and the merges): the most rows, or
  ``N%`` of the rows the SELECT returns, set aside in ``<target>__rejects`` rather than failing
  the task (see ``rejects``).
- ``SKIP_REJECTS_OVER_LIMIT`` (with ``REJECT_LIMIT``): ``true`` writes nothing at all when more
  rows do not fit than the limit allows; otherwise those rows are still set aside. The task fails
  either way.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import PurePosixPath

from sqlglot import exp

from etl_craft.config import ConnectorConfig
from etl_craft.config.project import sql_script
from etl_craft.core.enums import WITHOUT_SELECT, Handler, OffsetType, RefreshType, SqlAction
from etl_craft.core.enums_positions import RunFilter
from etl_craft.core.errors import MetadataError, SqlGuardError
from etl_craft.core.run_filters import read_run_filter, rows_of
from etl_craft.core.task_parameter_specs import (
    PIPELINE_ID_SUBSTITUTION_SPEC,
    PIPELINE_RUN_ID_SUBSTITUTION_SPEC,
    RUN_DATE_SUBSTITUTION_SPEC,
    SQL_BOOL_SPECS,
    SQL_LIST_SPECS,
    TASK_RUN_ID_SUBSTITUTION_SPEC,
    handler_parameter_names,
)
from etl_craft.core.task_parameters import read_bool, read_list
from etl_craft.core.text import (
    LINEAGE_RUN_DATE,
    TOKEN,
    is_safe_identifier,
    is_safe_object_ref,
    is_safe_order_term,
    split_statements,
    sql_parts,
    substitute_task_tokens,
    suggest,
)
from etl_craft.dialects.query_analysis import read_only_problem, read_outcome
from etl_craft.dialects.warehouse.base import STORAGE_PARAMETERS
from etl_craft.engine.repository.offsets import StoredOffset
from etl_craft.handlers.registry import TaskContext, require_event_files_unchanged
from etl_craft.handlers.sql.upload_controls import check_keys as check_upload_keys
from etl_craft.handlers.sql.watermarks import Watermark, read_watermark, source_pipelines
from etl_craft.warehouse.connection import warehouse_dialect

MERGES = frozenset({SqlAction.SCD1_MERGE, SqlAction.SCD2_MERGE})
WRITERS = frozenset(
    {
        SqlAction.CREATE_TABLE,
        SqlAction.OVERWRITE_TABLE,
        SqlAction.APPEND_TABLE,
        SqlAction.SCD1_MERGE,
        SqlAction.SCD2_MERGE,
    }
)
"""The actions that write rows into their target, and so have audit columns of their own."""
KEYED = MERGES | {SqlAction.DELETE_ROWS}


def lifecycle_conflict(target: str, writers: tuple[str, ...]) -> str:
    """Refuse SCD1 and SCD2 writers of one target, naming each ``PIPELINE.TASK (ACTION)``."""
    return (
        f"{target}: written by {' and '.join(writers)}; SCD1_MERGE keeps one row per key and "
        "SCD2_MERGE keeps every version, so one target takes one merge action; give these "
        "tasks the same SQL_ACTION, or write them to separate TARGET_OBJECTs"
    )


SCREENED = MERGES | {SqlAction.APPEND_TABLE, SqlAction.OVERWRITE_TABLE}
"""The actions that take ``REJECT_LIMIT``: they write into a target whose types already exist."""

# Each yes/no parameter, and the actions it applies to.
FLAGS: dict[str, frozenset[SqlAction]] = {
    "ALLOW_EMPTY": frozenset({SqlAction.CREATE_TABLE, SqlAction.OVERWRITE_TABLE}),
    "SCHEMA_EVOLUTION": frozenset({SqlAction.OVERWRITE_TABLE, *MERGES}),
    "PRESERVE_TARGET": frozenset({SqlAction.SCD1_MERGE}),
    "HARD_DELETE": frozenset({SqlAction.DELETE_ROWS}),
    "SECURE_VIEW": frozenset({SqlAction.CREATE_VIEW}),
    "SKIP_REJECTS_OVER_LIMIT": SCREENED,
}

PARAMETERS = handler_parameter_names(Handler.SQL)
"""The task parameters a SQL task reads."""


@dataclass(frozen=True)
class RejectLimit:
    """``REJECT_LIMIT``: at most ``value`` rows, or ``value`` percent of them."""

    value: float
    percent: bool

    def rows(self, source: int) -> int:
        """Return how many of ``source`` rows may be set aside."""
        return int(source * self.value / 100) if self.percent else int(self.value)

    def __str__(self) -> str:
        """Return the limit as written: ``100`` or ``0.5%``."""
        return f"{self.value:g}%" if self.percent else f"{self.value:g}"


@dataclass(frozen=True)
class SqlTask:
    """A SQL task's checked definition.

    ``select_sql`` is the SELECT with its tokens replaced, or ``None`` for ``WITHOUT_SELECT``;
    ``source`` names where it came from, for messages.
    """

    action: SqlAction
    target_object: str
    select_sql: str | None
    source: str
    merge_key: tuple[str, ...] = ()
    merge_compare_columns: tuple[str, ...] = ()
    dedupe_order: str | None = None
    schema_evolution: bool = False
    allow_empty: bool = True
    preserve_target: bool = False
    hard_delete: bool = False
    setup_for: SqlAction | None = None
    secure_view: bool = False
    reject_limit: RejectLimit | None = None
    skip_rejects_over_limit: bool = False
    watermark: Watermark | None = None
    bounded: bool = False


def read_sql_task(
    context: TaskContext, stored: StoredOffset | None = None, *, since_run_id: int = 0
) -> SqlTask:
    """Read and check a SQL task's parameters, naming the task where rule scopes fail.

    ``stored`` and ``since_run_id`` are where a watermark and ``SINCE_LAST_SUCCESS`` start.
    """
    require_event_files_unchanged(context)
    return _read_sql_task(context, stored, since_run_id)


def _refuse_select(params: Mapping[str, str], action: str) -> None:
    """Refuse a SELECT on an action that takes none, naming the parameter to remove."""
    names = ("SELECT_QUERY", "SCRIPT_FILE", "WATERMARK_SOURCE_PIPELINES")
    if given := [name for name in names if params.get(name)]:
        shape = (
            "; it creates the table from the target's columns in columns.csv"
            if action == SqlAction.SETUP_TABLE
            else ""
        )
        raise SqlGuardError(
            f"SQL_ACTION={action} takes no SELECT, but {given[0]} is set{shape}; remove "
            f"{given[0]} from this task"
        )


def _read_sql_task(context: TaskContext, stored: StoredOffset | None, since_run_id: int) -> SqlTask:
    """Read and check the SQL task's parameters; ``SqlGuardError`` or ``MetadataError`` if wrong."""
    params = context.task_params
    action = read_action(params)
    watermark = read_watermark(params, stored)
    target = (params.get("TARGET_OBJECT") or "").strip()
    if not target:
        raise SqlGuardError(f"TARGET_OBJECT is required for SQL_ACTION={action}")
    if not is_safe_object_ref(target):
        raise SqlGuardError(
            f"TARGET_OBJECT={target!r} must be 'schema.table' or 'database.schema.table', "
            "letters, digits and underscores only; without a database, the active Warehouse "
            "profile's is used"
        )
    task_label = f"{context.pipeline_code}.{context.task_code}"
    flags = {
        name: read_flag(params, name, action, applies, task=task_label)
        for name, applies in FLAGS.items()
    }
    if action == SqlAction.CREATE_VIEW:
        _refuse_view_storage(params)

    select_sql, source = None, "none"
    if action in WITHOUT_SELECT:
        _refuse_select(params, action)
    else:
        select_sql, source = _resolve_task_select(context, stored, since_run_id)

    merge_key = _columns(params, "MERGE_KEY", action, context) if action in KEYED else ()
    compare: tuple[str, ...] = ()
    dedupe_order = None
    if action in MERGES:
        compare = _columns(params, "MERGE_COMPARE_COLUMNS", action, context)
        check_upload_keys(f"{context.pipeline_code}.{context.task_code}", merge_key, compare)
        dedupe_order = _dedupe_order(params.get("MERGE_DEDUPE_ORDER"))
    else:
        for name in ("MERGE_COMPARE_COLUMNS", "MERGE_DEDUPE_ORDER"):
            if params.get(name):
                raise SqlGuardError(
                    f"{name} applies only to SCD1_MERGE and SCD2_MERGE, not {action}"
                )
    if action not in KEYED and params.get("MERGE_KEY"):
        raise SqlGuardError(f"MERGE_KEY does not apply to SQL_ACTION={action}")
    reject_limit = read_reject_limit(params, action)

    return SqlTask(
        action=action,
        target_object=target,
        select_sql=select_sql,
        source=source,
        merge_key=merge_key,
        merge_compare_columns=compare,
        dedupe_order=dedupe_order,
        schema_evolution=flags["SCHEMA_EVOLUTION"],
        allow_empty=flags["ALLOW_EMPTY"],
        preserve_target=flags["PRESERVE_TARGET"],
        hard_delete=flags["HARD_DELETE"],
        setup_for=read_setup_for(params.get("SETUP_FOR"), action),
        secure_view=flags["SECURE_VIEW"],
        reject_limit=reject_limit,
        skip_rejects_over_limit=flags["SKIP_REJECTS_OVER_LIMIT"],
        watermark=watermark,
        bounded=action not in WITHOUT_SELECT and bounded_definition(context.config, params),
    )


def read_action(params: Mapping[str, str]) -> SqlAction:
    """Parse action names with execution's case and whitespace rules."""
    written = (params.get("SQL_ACTION") or "").strip()
    actions = [member.value for member in SqlAction]
    if written.upper() in actions:
        return SqlAction(written.upper())
    hints = suggest(written.upper(), actions)
    hint = f" — did you mean: {', '.join(hints)}" if hints else ""
    raise SqlGuardError(
        f"SQL_ACTION={written!r} is not one of {', '.join(actions)}{hint}"
        if written
        else f"SQL_ACTION is required; one of {', '.join(actions)}"
    )


def rereads_on_full_refresh(params: Mapping[str, str]) -> bool:
    """Whether a SQL task reads from a stored position, so a full refresh reads every row again.

    A task with ``WATERMARK_COLUMN`` or ``PIPELINE_RUN_ID_FILTER`` does; any other task reads
    the same rows in a full refresh as in an ordinary run.
    """
    run_filter = read_run_filter(params, task="SQL task", handler=Handler.SQL)
    return "WATERMARK_COLUMN" in params or run_filter != RunFilter.NONE


def read_flag(
    params: Mapping[str, str],
    name: str,
    action: SqlAction,
    applies: frozenset[SqlAction],
    *,
    task: str = "SQL task",
) -> bool:
    """Read a flag with the action applicability and default used by SQL execution."""
    enabled = read_bool(params, SQL_BOOL_SPECS[name], task=task, handler=Handler.SQL)
    if name in params and action not in applies:
        names = ", ".join(sorted(applies))
        raise SqlGuardError(f"{name} applies only to {names}, not SQL_ACTION={action}")
    return enabled


def _refuse_view_storage(params: Mapping[str, str]) -> None:
    storage = [name for name in ("TABLE_FORMAT", *STORAGE_PARAMETERS) if params.get(name)]
    if storage:
        raise SqlGuardError(
            f"SQL_ACTION=CREATE_VIEW takes no {storage[0]}: a view stores no data; "
            "remove the parameter"
        )


@dataclass(frozen=True)
class _SelectRuntime:
    """Execution values used to expand tokens in a task's SELECT."""

    pipeline_run_id: int
    refresh_type: str
    run_date: date = LINEAGE_RUN_DATE
    pipeline_id: int = 0
    task_run_id: int = 0
    stored: StoredOffset | None = None
    event_values: Mapping[str, tuple[str, ...]] | None = None
    since_run_id: int = 0


def _run_filter(params: Mapping[str, str], source: str, runtime: _SelectRuntime) -> str | None:
    """Return what ``$$pipeline_run_id_filter`` becomes, or ``None`` when the task has none."""
    chosen = read_run_filter(params, task=source, handler=Handler.SQL)
    if chosen == RunFilter.NONE:
        return None
    if runtime.refresh_type == RefreshType.FULL:
        return "1=1"
    return rows_of(
        chosen,
        pipeline_id=runtime.pipeline_id,
        since_run_id=runtime.since_run_id,
        run_id=runtime.pipeline_run_id,
    )


def _resolve_task_select(
    context: TaskContext, stored: StoredOffset | None, since_run_id: int
) -> tuple[str, str]:
    raw, source = read_select(context.config, context.task_params)
    from etl_craft.core.rule_flags import placeholder, replace_scopes

    raw = replace_scopes(raw, placeholder, owner=f"{context.pipeline_code}.{context.task_code}")
    return _substitute_select(
        context.config,
        context.task_params,
        raw,
        source,
        _SelectRuntime(
            pipeline_run_id=context.pipeline_run_id,
            refresh_type=context.refresh_type,
            run_date=context.run_date,
            pipeline_id=context.pipeline_id,
            task_run_id=context.task_run_id,
            stored=stored,
            event_values={
                "event_files": context.event_files,
                "event_keys": context.event_keys,
                "upload_ids": tuple(str(upload.upload_id) for upload in context.uploads),
            },
            since_run_id=since_run_id,
        ),
    )


def resolve_select(
    config: ConnectorConfig,
    params: Mapping[str, str],
    *,
    pipeline_run_id: int,
    refresh_type: str,
    run_date: date = LINEAGE_RUN_DATE,
    pipeline_id: int = 0,
    task_run_id: int = 0,
    stored: StoredOffset | None = None,
    event_values: Mapping[str, tuple[str, ...]] | None = None,
) -> tuple[str, str]:
    """Return a SQL task's SELECT, inline or from its file, with the tokens replaced.

    Also returns where it came from, for messages. ``SqlGuardError`` or ``MetadataError`` when
    the task has no usable single read-only SELECT.
    """
    raw, source = read_select(config, params)
    from etl_craft.core.rule_flags import placeholder, replace_scopes

    raw = replace_scopes(raw, placeholder)
    return _substitute_select(
        config,
        params,
        raw,
        source,
        _SelectRuntime(
            pipeline_run_id=pipeline_run_id,
            refresh_type=refresh_type,
            run_date=run_date,
            pipeline_id=pipeline_id,
            task_run_id=task_run_id,
            stored=stored,
            event_values=event_values,
        ),
    )


def _substitute_select(
    config: ConnectorConfig,
    params: Mapping[str, str],
    raw: str,
    source: str,
    runtime: _SelectRuntime,
) -> tuple[str, str]:
    from etl_craft.dialects.warehouse.uploads import upload_select

    raw = upload_select(
        raw,
        len((runtime.event_values or {}).get("upload_ids", ())),
        validating=runtime.pipeline_run_id == 0,
    )
    # Tokens first: a ``$$`` would otherwise read as a dollar-quoted string when splitting.
    watermark = read_watermark(params, runtime.stored)
    bounded = bounded_definition(config, params)
    substituted = substitute_task_tokens(
        raw,
        pipeline_run_id=runtime.pipeline_run_id,
        run_filter=_run_filter(params, source, runtime),
        pipeline_run_id_substitution=read_bool(
            params, PIPELINE_RUN_ID_SUBSTITUTION_SPEC, task=source, handler=Handler.SQL
        ),
        pipeline_id_substitution=read_bool(
            params, PIPELINE_ID_SUBSTITUTION_SPEC, task=source, handler=Handler.SQL
        ),
        task_run_id_substitution=read_bool(
            params, TASK_RUN_ID_SUBSTITUTION_SPEC, task=source, handler=Handler.SQL
        ),
        pipeline_id=runtime.pipeline_id,
        task_run_id=runtime.task_run_id,
        source=source,
        run_date=runtime.run_date,
        run_date_substitution=read_bool(
            params, RUN_DATE_SUBSTITUTION_SPEC, task=source, handler=Handler.SQL
        ),
        watermark_literals=watermark.literals(config, bounded) if watermark is not None else None,
        event_literals={
            name: event_literals(config, (runtime.event_values or {}).get(name, ()))
            for name in ("event_files", "event_keys")
        }
        if runtime.pipeline_run_id
        else None,
    )
    dialect = warehouse_dialect(config).sqlglot_dialect if config.warehouse is not None else None
    statements = (
        [substituted.strip().removesuffix(";")]
        if read_outcome(substituted, dialect) == (None, None)
        else split_statements(substituted)
    )
    if len(statements) != 1:
        raise SqlGuardError(
            f"{source} must hold exactly one SELECT; it holds {len(statements)} statements"
        )
    select_sql = statements[0]
    dialect = warehouse_dialect(config).sqlglot_dialect if config.warehouse is not None else None
    problem = read_only_problem(select_sql, dialect)
    if problem is not None:
        raise SqlGuardError(
            f"{source} must be a read-only SELECT (the engine writes the target itself); it "
            f"{problem}"
        )
    return select_sql, source


def _columns(
    params: Mapping[str, str], name: str, action: SqlAction, context: TaskContext
) -> tuple[str, ...]:
    if name not in params:
        raise SqlGuardError(f"{name} is required for SQL_ACTION={action}: '|'-separated columns")
    task_label = f"{context.pipeline_code}.{context.task_code}"
    columns = read_list(params, SQL_LIST_SPECS[name], task=task_label, handler=Handler.SQL)
    value = params[name]
    if not columns:
        raise SqlGuardError(f"{name} is required for SQL_ACTION={action}: '|'-separated columns")
    bad = [column for column in columns if not is_safe_identifier(column)]
    if bad:
        raise SqlGuardError(
            f"{name}={value!r}: {', '.join(repr(b) for b in bad)} is not a plain column name"
        )
    seen = set()
    for column in columns:
        if column.lower() in seen:
            raise SqlGuardError(
                f"{task_label}: {name}={value!r} repeats column "
                f"{column!r}; keep each column once, preserving the intended order"
            )
        seen.add(column.lower())
    return columns


def read_setup_for(value: str | None, action: SqlAction) -> SqlAction | None:
    """Parse the optional creation contract and refuse non-writing actions."""
    if value is None or not value.strip():
        return None
    if action != SqlAction.SETUP_TABLE:
        raise SqlGuardError(f"SETUP_FOR applies only to SETUP_TABLE, not SQL_ACTION={action}")
    written = value.strip().upper()
    if written not in WRITERS:
        raise SqlGuardError(
            f"SETUP_FOR={value!r} must name the action that writes the table: "
            f"{', '.join(sorted(WRITERS))}"
        )
    return SqlAction(written)


def _dedupe_order(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    terms = [term.strip() for term in value.split(",")]
    bad = [term for term in terms if not is_safe_order_term(term)]
    if bad:
        raise SqlGuardError(
            f"MERGE_DEDUPE_ORDER={value!r}: {', '.join(repr(b) for b in bad)} is not "
            "'column [ASC|DESC] [NULLS FIRST|LAST]'"
        )
    return ", ".join(terms)


def read_reject_limit(params: Mapping[str, str], action: SqlAction) -> RejectLimit | None:
    """Validate the budget and its relationship to rejection-limit skipping."""
    limit = _reject_limit(params.get("REJECT_LIMIT"), action)
    if (
        read_flag(params, "SKIP_REJECTS_OVER_LIMIT", action, FLAGS["SKIP_REJECTS_OVER_LIMIT"])
        and limit is None
    ):
        raise SqlGuardError(
            "SKIP_REJECTS_OVER_LIMIT applies only with REJECT_LIMIT: set the limit, or remove it"
        )
    return limit


def _reject_limit(value: str | None, action: SqlAction) -> RejectLimit | None:
    """Validate the handler's screened-row rejection budget."""
    if value is None or not value.strip():
        return None
    if action not in SCREENED:
        raise SqlGuardError(
            f"REJECT_LIMIT applies only to {', '.join(sorted(SCREENED))}, not SQL_ACTION={action}"
        )
    written = value.strip()
    percent = written.endswith("%")
    number = written.removesuffix("%").strip()
    try:
        parsed = float(number) if percent else int(number)
    except ValueError:
        parsed = -1
    if not 0 <= parsed <= (100 if percent else math.inf):
        raise SqlGuardError(
            f"REJECT_LIMIT={value!r} must be a whole number of rows, such as 100, or a percentage "
            "of the rows the SELECT returns from 0% to 100%, such as 0.5%"
        )
    return RejectLimit(parsed, percent)


def event_literals(config: ConnectorConfig, values: tuple[str, ...]) -> str:
    """Render paths and signal ids with the same dialect-aware literal escaping."""
    dialect = warehouse_dialect(config).sqlglot_dialect if config.warehouse is not None else None
    return ", ".join(
        exp.Literal.string(value).sql(dialect=dialect).replace(":", "\\:") for value in values
    )


def read_select(config: ConnectorConfig, params: Mapping[str, str]) -> tuple[str, str]:
    """Read the one configured SELECT without substituting its tokens."""
    inline = params.get("SELECT_QUERY")
    file_name = params.get("SCRIPT_FILE")
    if inline and file_name:
        raise SqlGuardError(
            "set SELECT_QUERY or SCRIPT_FILE, not both: the task would have two SELECTs"
        )
    if file_name:
        path = sql_script(config, file_name)
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise MetadataError(
                f"SCRIPT_FILE={file_name!r}: cannot read {path}: {error}"
            ) from error
        source = f"SCRIPT_FILE={file_name!r}"
        if path.name != PurePosixPath(file_name.strip()).name:
            source += f" as {path.name}"
    elif inline:
        raw, source = inline, "SELECT_QUERY"
    else:
        raise SqlGuardError(
            f"SQL_ACTION={params.get('SQL_ACTION')} needs a SELECT: set SELECT_QUERY, or "
            "SCRIPT_FILE naming a project path such as sql_scripts/orders.sql"
        )
    return raw, source


def bounded_definition(config: ConnectorConfig, params: Mapping[str, str]) -> bool:
    """Require an explicit max token before enabling a bounded timestamp reader."""
    raw, _ = read_select(config, params)
    bounded = any(
        match[1] == "watermark_max"
        for part, protected in sql_parts(raw, placeholders=True)
        if not protected
        for match in TOKEN.finditer(part)
    )
    if bounded and params.get("WATERMARK_TYPE", "").strip().upper() != OffsetType.TIMESTAMP:
        raise SqlGuardError(
            f"WATERMARK_TYPE={params.get('WATERMARK_TYPE')!r} with $$watermark_max; "
            "bounded windows require TIMESTAMP and both $$watermark and $$watermark_max"
        )
    compared = {name.strip().lower() for name in params.get("MERGE_COMPARE_COLUMNS", "").split("|")}
    if bounded and params.get("WATERMARK_COLUMN", "").strip().lower() in compared:
        raise SqlGuardError(
            f"WATERMARK_COLUMN={params.get('WATERMARK_COLUMN')!r} is in MERGE_COMPARE_COLUMNS; "
            "a bounded source position is not a business change; remove it from compare columns"
        )
    if "WATERMARK_SOURCE_PIPELINES" in params:
        source_pipelines(params)
        if not bounded:
            raise SqlGuardError(
                "WATERMARK_SOURCE_PIPELINES requires a bounded TIMESTAMP definition; "
                "use both $$watermark and $$watermark_max"
            )
    return bounded
