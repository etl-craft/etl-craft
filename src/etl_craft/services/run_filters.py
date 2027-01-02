"""``validate`` findings on what a task does with the rows that a failed run left behind."""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy.engine import Connection
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.optimizer.scope import Scope, traverse_scope

from etl_craft.core.enums import BusinessRuleLevel, Handler, SqlAction
from etl_craft.core.enums_positions import CommitPositions
from etl_craft.core.errors import EtlCraftError
from etl_craft.core.run_filters import reads_since
from etl_craft.dialects.business_rules import expand_scope
from etl_craft.dialects.query_analysis import read_query
from etl_craft.engine.repository.business_rules import fetch_business_rules_for_task
from etl_craft.engine.repository.validation import ActiveTask
from etl_craft.handlers.lineage import dialect_and_catalog, table_name
from etl_craft.handlers.registry import TaskContext
from etl_craft.handlers.sql.spec import MERGES, read_sql_task

SINCE = "PIPELINE_RUN_ID_FILTER=SINCE_LAST_SUCCESS"


@dataclass(frozen=True)
class PipelineTasks:
    """A task's pipeline: how it commits positions, its active tasks and those before the task."""

    commit_positions: str | None
    tasks: Sequence[ActiveTask]
    params: Mapping[int, Mapping[str, str]]
    before: Collection[int]
    """The tasks that always succeed before this one."""


def findings(
    conn: Connection, context: TaskContext, pipeline: PipelineTasks
) -> list[tuple[bool, str]]:
    """Return each finding on the task, marked failing or warning."""
    found = _appended_again(context, pipeline)
    warehouse = context.config.warehouse
    if warehouse is None:
        return found
    dialect, catalog = dialect_and_catalog(context.config)
    read = (
        _checked_tables(conn, context.task_id, catalog)
        if context.handler == Handler.BUSINESS_RULES
        else _filtered_tables(context, dialect, catalog, warehouse.schema)
    )
    merged = {
        table_name(_target(params).split("."), catalog): task.task_code
        for task in pipeline.tasks
        if _action(params := pipeline.params[task.task_id]) in MERGES
    }
    if not reads_since(context.task_params):
        return found + _missed(pipeline, read, merged)
    if context.handler == Handler.SQL:
        found += _unchecked(conn, pipeline, read, catalog) + _repeated(context, read, merged)
    return found


def _action(params: Mapping[str, str]) -> str:
    return (params.get("SQL_ACTION") or "").strip().upper()


def _target(params: Mapping[str, str]) -> str:
    return (params.get("TARGET_OBJECT") or "").strip().lower()


def _appended_again(context: TaskContext, pipeline: PipelineTasks) -> list[tuple[bool, str]]:
    """Name an append that writes a failed run's rows again.

    An append whose target an earlier task first clears with ``DELETE_ROWS`` is a
    delete-and-load: a failed run's rows are deleted again before the next run appends.
    """
    params = context.task_params
    if pipeline.commit_positions == CommitPositions.RUN:
        mode, remedy = "in a COMMIT_POSITIONS=RUN pipeline", "COMMIT_POSITIONS=TASK"
    elif reads_since(params):
        mode, remedy = f"with {SINCE}", "PIPELINE_RUN_ID_FILTER=true"
    else:
        return []
    if _action(params) != SqlAction.APPEND_TABLE or any(
        _action(task) == SqlAction.DELETE_ROWS and _target(task) == _target(params)
        for task in (pipeline.params[task_id] for task_id in pipeline.before)
    ):
        return []
    return [
        (
            False,
            f"SQL_ACTION APPEND_TABLE {mode}: when the run fails, the "
            "next run reads the same source range and appends its rows again; use a merge "
            "action, delete the rows first with a DELETE_ROWS task on the same target that "
            f"this task depends on with .SUCCESS, or set {remedy}",
        )
    ]


def _missed(
    pipeline: PipelineTasks, read: frozenset[str], merged: Mapping[str, str]
) -> list[tuple[bool, str]]:
    """Name each merged table whose rows from a failed run the task never reads."""
    if pipeline.commit_positions != CommitPositions.RUN:
        return []
    return [
        (
            False,
            f"reads only its own run's rows of {table}, which {merged[table]} merges, in a "
            "COMMIT_POSITIONS=RUN pipeline: rows that a failed run merged stay under that run "
            f"when the next one reads them again, so this task misses them; set {SINCE}",
        )
        for table in sorted(read & merged.keys())
    ]


def _repeated(
    context: TaskContext, read: frozenset[str], merged: Mapping[str, str]
) -> list[tuple[bool, str]]:
    """Name what a merge reads that can hold one key for each of several runs."""
    params = context.task_params
    tables = sorted(read - merged.keys())
    if _action(params) not in MERGES or "MERGE_DEDUPE_ORDER" in params or not tables:
        return []
    return [
        (
            False,
            f"{SINCE} without MERGE_DEDUPE_ORDER: after a failed run {', '.join(tables)} can "
            "hold a MERGE_KEY once for each run, which fails the merge; set MERGE_DEDUPE_ORDER "
            "to keep the newest row",
        )
    ]


def _unchecked(
    conn: Connection, pipeline: PipelineTasks, read: frozenset[str], catalog: str | None
) -> list[tuple[bool, str]]:
    """Name each rules task whose checks leave out rows that the task now reads."""
    return [
        (
            True,
            f"{SINCE} reads rows of failed runs from {table}, but {task.task_code} checks only "
            f"the current run's rows of it, so rows nobody checked would pass; set {SINCE} on "
            f"{task.task_code} too",
        )
        for task in pipeline.tasks
        if task.handler == Handler.BUSINESS_RULES
        and task.task_id in pipeline.before
        and not reads_since(pipeline.params[task.task_id])
        for table in sorted(read & _checked_tables(conn, task.task_id, catalog))
    ]


def _checked_tables(conn: Connection, task_id: int, catalog: str | None) -> frozenset[str]:
    """Return the tables of which the task's rules check only the rows of the chosen runs."""
    return frozenset(
        table_name(rule.target_table.split("."), catalog)
        for rule in fetch_business_rules_for_task(conn, task_id)
        if rule.business_rule_level == BusinessRuleLevel.ROW
        or expand_scope(rule.business_rule_sql) != rule.business_rule_sql
    )


def _filtered_tables(
    context: TaskContext, dialect: str | None, catalog: str | None, schema: str
) -> frozenset[str]:
    """Return the tables whose rows ``$$pipeline_run_id_filter`` selects in the task's SELECT.

    One that the SELECT names without a schema is in ``schema``, the profile's.
    """
    if context.handler != Handler.SQL:
        return frozenset()
    try:
        select = read_sql_task(context).select_sql
        root = None if select is None else read_query(select, dialect).root
        if not isinstance(root, exp.Query):
            return frozenset()
        scopes = {id(scope.expression): scope for scope in traverse_scope(root)}
        return frozenset(
            table_name((table.catalog, table.db or schema, table.name), catalog)
            for condition in root.find_all(exp.EQ, exp.Between)
            if condition.this.name.lower() == "ec_pipeline_run_id"
            and isinstance(condition.this, exp.Column)
            and isinstance(condition.args.get("expression", condition.args.get("low")), exp.Literal)
            and (scope := scopes.get(id(condition.find_ancestor(exp.Select)))) is not None
            for table in _tables(scope, condition.this)
        )
    except (EtlCraftError, SqlglotError):
        return frozenset()  # The task's own check reports a definition that cannot run.


def _tables(scope: Scope, column: exp.Column) -> Iterator[exp.Table]:
    """Yield the tables that can fill ``column`` in a SELECT, through CTEs and derived tables."""
    for alias, (_, source) in scope.selected_sources.items():
        if column.table and column.table.lower() != alias.lower():
            continue
        if isinstance(source, Scope):
            for part, filled in _filling(source, column.name.lower()):
                yield from _tables(part, filled)
        else:
            yield source


def _filling(
    scope: Scope, name: str, names: Sequence[str] = ()
) -> Iterator[tuple[Scope, exp.Column]]:
    """Yield the columns that fill column ``name`` of a CTE or derived table, each in its SELECT.

    ``names`` are the table's column names, which a set operation takes from its first SELECT.
    """
    selected = scope.expression.selects if isinstance(scope.expression, exp.Query) else []
    names = names or scope.outer_columns or [column.alias_or_name for column in selected]
    for part in scope.set_operation_scopes:
        yield from _filling(part, name, names)
    if scope.set_operation_scopes:
        return
    places = [place for place, known in enumerate(names) if known.lower() == name]
    if places and len(selected) == len(names) and not any(column.is_star for column in selected):
        chosen = [selected[place] for place in places]
    else:
        chosen = [
            column
            for column in selected
            if (_keeps(column, name) if column.is_star else column.alias_or_name.lower() == name)
        ]
    for column in chosen:
        if column.is_star:
            yield scope, exp.column(name, table=column.args.get("table"))
        else:
            yield from ((scope, used) for used in column.find_all(exp.Column))


def _keeps(star: exp.Expr, name: str) -> bool:
    """Whether ``*`` still holds column ``name``, which its EXCEPT or RENAME can take out."""
    options = (star if isinstance(star, exp.Star) else star.this).args
    renamed = [column.this for column in options.get("rename") or ()]
    return all(
        column.name.lower() != name for column in (*(options.get("except_") or ()), *renamed)
    )
