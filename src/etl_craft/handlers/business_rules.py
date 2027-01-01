"""Run complete row and table checks, publishing serialized evidence per rule.

Normal checks judge the active rows of the runs that ``PIPELINE_RUN_ID_FILTER`` selects, this
run's unless it says otherwise, and retire flags for absent keys. A forced check judges every row,
and so does a one-time full refresh, in which the tasks after the rules read every row.

The rows that break a ``REJECT`` rule are copied into ``<checked table>__rejects``.
"""

from __future__ import annotations

import contextvars
import itertools
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

from sqlalchemy import TextClause, text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import QueuePool

from etl_craft.config.targets import active_catalog
from etl_craft.core.binds import bind_batches
from etl_craft.core.business_rules import (
    RULE_TEXT_LIMIT,
    TableRuleResult,
    copies_rejects,
    rule_shape_problem,
    table_columns_problem,
    table_result,
)
from etl_craft.core.enums import BusinessRuleLevel, Handler, RunStatus
from etl_craft.core.enums_positions import RunFilter
from etl_craft.core.errors import ConfigurationError, EtlCraftError, HandlerError, SqlGuardError
from etl_craft.core.run_filters import read_run_filter, rows_of
from etl_craft.core.text import (
    as_subquery,
    is_safe_identifier,
    is_safe_object_ref,
    qualify,
    split_object_ref,
)
from etl_craft.dialects.business_rules import (
    existing_flag_keys,
    expand_scope,
    key_identifier,
    output_key,
    quote_output_key,
    rule_namespace,
    rule_problem,
    scope_cte,
    table_identifier,
)
from etl_craft.dialects.query_analysis import output_columns
from etl_craft.dialects.warehouse import WarehouseDialect
from etl_craft.engine import locks
from etl_craft.engine.repository.business_rules import BusinessRule
from etl_craft.engine.task_store import RuleEnding, TaskStore
from etl_craft.handlers.registry import HandlerResult, TaskContext, task_store
from etl_craft.handlers.rule_rejects import BrokenRows, RuleRejects
from etl_craft.warehouse.connection import open_warehouse, warehouse_dialect, warehouse_relation

logger = logging.getLogger(__name__)
# The task log names at most this many newly flagged keys per rule; AUD_ holds them all.
FLAGGED_KEYS_LOGGED = 20


@dataclass(frozen=True)
class RuleOutcome:
    """What one rule did: the keys it flagged and cleared, or that it had already run.

    ``flagged`` counts the keys that had no flag yet, ``failing`` all that break the rule in this
    run, and ``rejected`` the rows copied into the reject table (None for a rule that copies none).
    """

    rule_id: int = 0
    returned: int = 0
    dropped: int = 0
    flagged: int = 0
    failing: int = 0
    cleared: int = 0
    gone: int = 0
    skipped: bool = False
    rejected: int | None = None
    result: TableRuleResult | None = None


@dataclass(frozen=True)
class _Rule:
    """A checked rule, with its table's full name."""

    rule: BusinessRule
    table: str

    @property
    def copies(self) -> bool:
        """Whether its broken rows are copied into the reject table."""
        return copies_rejects(self.rule.business_rule_level, self.rule.business_rule_type)


class _RuleFailedError(Exception):
    """A rule failed; the message names it, the step and the cause."""


def run(context: TaskContext, engine_db: Engine | TaskStore) -> HandlerResult:
    """Run active rules wave by wave and return row counts and table observations."""
    config = context.config
    if config.warehouse is None:
        raise ConfigurationError("a BUSINESS_RULES task needs a Warehouse section")
    store = task_store(context, engine_db)
    state = store.state()
    rules = list(state.rules)
    if not rules:
        raise HandlerError(
            f"task {context.task_code} has HANDLER=BUSINESS_RULES but no active row in "
            "CFG_BUSINESS_RULES"
        )
    catalog = active_catalog(config)
    dialect = warehouse_dialect(config)
    checked = [check_rule(rule, catalog, dialect.sqlglot_dialect) for rule in rules]
    scope, checked_rows = _run_scope(context, state.since_run_id)
    logger.info(
        "%d business rule(s) in %d wave(s), over %s",
        len(checked),
        len({rule.sequence_number for rule in rules}),
        checked_rows,
    )
    failing = cleared = 0
    rejected: list[int] = []
    values: dict[str, object] = {}
    with open_warehouse(
        config,
        store,
        poolclass=QueuePool,
        pool_size=min(max(config.limits.max_parallel_tasks, 1), len(checked)),
        max_overflow=0,
        standard_sql=True,
    ) as warehouse:
        if problem := dialect.unsuitable(warehouse, config.warehouse.schema):
            raise HandlerError(f"{context.pipeline_code}.{context.task_code}: {problem}")
        runner = _RuleRunner(context, store, warehouse, scope, dialect)
        for number, wave in itertools.groupby(checked, key=lambda r: r.rule.sequence_number):
            outcomes = runner.wave(number, list(wave))
            for outcome in outcomes:
                if not outcome.skipped:
                    values[f"BUSINESS_RULE_{outcome.rule_id}"] = {
                        "returned": outcome.returned,
                        "flagged": outcome.flagged,
                        "cleared": outcome.cleared,
                        "gone": outcome.gone,
                        "dropped": outcome.dropped,
                    }
            for outcome in outcomes:
                if outcome.result is not None:
                    values[f"BUSINESS_RULE_{outcome.rule_id}"] = {
                        "passed": outcome.result.passed,
                        "observed": outcome.result.observed,
                        "detail": outcome.result.detail,
                    }
            failing += sum(outcome.failing for outcome in outcomes)
            cleared += sum(outcome.cleared for outcome in outcomes)
            rejected += [o.rejected for o in outcomes if o.rejected is not None]
    logger.info("business rules done: %d key(s) break a rule, %d cleared", failing, cleared)
    return HandlerResult(
        insert_count=failing,
        update_count=cleared,
        reject_count=sum(rejected) if rejected else None,
        variables=values,
    )


def _run_scope(context: TaskContext, since_run_id: int) -> tuple[str, str]:
    """Return the condition on the rows the rules check, and what the log calls them."""
    task = f"{context.pipeline_code}.{context.task_code}"
    chosen = read_run_filter(context.task_params, task=task, handler=Handler.BUSINESS_RULES)
    if context.force or context.full_refresh:
        return "1=1", f"every row ({'forced' if context.force else 'full refresh'})"
    run_id = int(context.pipeline_run_id)
    rows = rows_of(
        chosen,
        pipeline_id=context.pipeline_id,
        since_run_id=since_run_id,
        run_id=run_id,
        alias="t.",
    )
    if chosen == RunFilter.THIS_RUN:
        return rows, f"pipeline_run_id={run_id}"
    return rows, f"this pipeline's runs {since_run_id + 1} to {run_id}"


def check_rule(rule: BusinessRule, catalog: str, dialect: str | None = None) -> _Rule:
    """Check a rule's definition before any rule runs; ``SqlGuardError`` naming what is wrong.

    ``dialect`` is the warehouse's sqlglot dialect the rule's SQL is read in.
    """
    name = f"business rule {rule.business_rule_name!r} (BUSINESS_RULE_ID={rule.business_rule_id})"
    if not rule.target_active:
        raise SqlGuardError(
            f"{name}: target contract {rule.target_table!r} has ACTIVE_FLAG=N; "
            "reactivate its CFG_TABLES row or deactivate this rule"
        )
    if problem := rule_shape_problem(
        rule.business_rule_level, rule.business_rule_key_column, rule.business_rule_type
    ):
        raise SqlGuardError(f"{name}: {problem}")
    if rule.business_rule_level == BusinessRuleLevel.ROW and not is_safe_identifier(
        rule.business_rule_key_column or ""
    ):
        raise SqlGuardError(
            f"{name}: BUSINESS_RULE_KEY_COLUMN={rule.business_rule_key_column!r} is not a plain "
            "column name"
        )
    try:
        split_object_ref(rule.target_table, param_name="TARGET_TABLE")
    except HandlerError as error:
        raise SqlGuardError(f"{name}: {error}") from error
    problem = rule_problem(
        rule.business_rule_sql,
        None
        if rule.business_rule_level == BusinessRuleLevel.TABLE
        else rule.business_rule_key_column,
        dialect,
    )
    if problem is not None:
        raise SqlGuardError(f"{name}: BUSINESS_RULE_SQL {problem}")
    table = qualify(rule.target_table, catalog)
    if not is_safe_object_ref(table):
        raise SqlGuardError(
            f"{name}: TARGET_TABLE={table!r}; expected schema.table or catalog.schema.table "
            "with plain SQL identifiers; correct the CFG_TABLES catalog/schema/table contract"
        )
    return _Rule(rule, table)


def check_output(checked: _Rule, context: TaskContext, warehouse: Engine) -> str:
    """Resolve wildcard or unparsed projections through the warehouse without returning rows."""
    rule = checked.rule
    if rule.business_rule_level == BusinessRuleLevel.TABLE:
        columns = output_columns(
            expand_scope(rule.business_rule_sql),
            dialect=warehouse_dialect(context.config).sqlglot_dialect,
        )
        if columns is not None:
            if problem := table_columns_problem(columns):
                raise SqlGuardError(
                    f"business rule {rule.business_rule_name!r} on task "
                    f"{context.pipeline_code}.{context.task_code}: query {problem}"
                )
            return ""
        try:
            table_query(checked, context, warehouse, None)
        except SQLAlchemyError as error:
            raise SqlGuardError(
                f"business rule {rule.business_rule_name!r} on task "
                f"{context.pipeline_code}.{context.task_code}: could not verify TABLE output; "
                "expected PASSED and optionally OBSERVED, DETAIL; correct BUSINESS_RULE_SQL "
                f"or restore target {checked.table!r}/the warehouse; warehouse reported: {error}"
            ) from error
        return ""
    assert rule.business_rule_key_column is not None
    prefix = rule_namespace(rule.business_rule_sql)
    rows = prefix + "scope"
    query = expand_scope(rule.business_rule_sql, rows)
    dialect = warehouse_dialect(context.config).sqlglot_dialect
    if key := output_key(rule.business_rule_sql, rule.business_rule_key_column, dialect):
        return key
    table = warehouse_relation(context.config, checked.table)
    sql = (
        f"WITH {scope_cte(table, '1=0', rows, dialect)} "
        f"SELECT * FROM {as_subquery(query)} {prefix}output WHERE 1=0"
    )
    try:
        with (
            warehouse.connect() as conn,
            conn.execute(
                text(sql),
                {
                    "pipeline_id": context.pipeline_id,
                    "pipeline_run_id": context.pipeline_run_id,
                    "task_run_id": context.task_run_id,
                },
            ) as result,
        ):
            assert result.cursor is not None
            # As the warehouse spells them: keys() gives Snowflake's ORDER_ID as order_id.
            columns = [column[0] for column in result.cursor.description]
    except SQLAlchemyError as error:
        raise SqlGuardError(
            f"business rule {rule.business_rule_name!r}: could not verify BUSINESS_RULE_SQL "
            f"output for BUSINESS_RULE_KEY_COLUMN={rule.business_rule_key_column!r}; "
            "expected a complete read-only SELECT returning that key; restore the target/warehouse "
            f"connection or correct the rule and run validate again; warehouse reported: {error}"
        ) from error
    found = next(
        (name for name in columns if name.lower() == rule.business_rule_key_column.lower()), None
    )
    if found is None:
        raise SqlGuardError(
            f"business rule {rule.business_rule_name!r}: BUSINESS_RULE_SQL returns {columns!r}; "
            f"expected BUSINESS_RULE_KEY_COLUMN={rule.business_rule_key_column!r}; "
            "select that target row key in BUSINESS_RULE_SQL"
        )
    return quote_output_key(found, dialect)


def _log_outcome(checked: _Rule, outcome: RuleOutcome, new: list[str], seconds: float) -> None:
    """Log a row rule's counts and the first newly flagged keys."""
    name = checked.rule.business_rule_name
    logger.info(
        "rule %s on %s: %d returned, %d flagged, %d cleared, %d gone, %d dropped (%.2fs)",
        name,
        checked.table,
        outcome.returned,
        outcome.flagged,
        outcome.cleared,
        outcome.gone,
        outcome.dropped,
        seconds,
    )
    if outcome.rejected:
        logger.info(
            "rule %s: %d row(s) copied to %s__rejects", name, outcome.rejected, checked.table
        )
    if new:
        logger.info(
            "rule %s flagged keys (%d of %d): %s",
            name,
            min(len(new), FLAGGED_KEYS_LOGGED),
            len(new),
            ", ".join(str(key) for key in new[:FLAGGED_KEYS_LOGGED]),
        )


class _RuleRunner:
    """Runs rules against one warehouse engine, recording each in the Engine DB."""

    def __init__(
        self,
        context: TaskContext,
        store: TaskStore,
        warehouse: Engine,
        scope: str,
        dialect: WarehouseDialect,
    ) -> None:
        self.context = context
        self.store = store
        self.warehouse = warehouse
        self.scope = scope
        self.dialect = dialect
        self.rejects = RuleRejects(context, store, warehouse)

    def wave(self, number: int, rules: list[_Rule]) -> list[RuleOutcome]:
        """Run one wave's rules in parallel; ``HandlerError`` naming every rule that failed."""
        names = ", ".join(rule.rule.business_rule_name for rule in rules)
        logger.info("wave SEQUENCE_NUMBER=%d: %s", number, names)
        agents = min(max(self.context.config.limits.max_parallel_tasks, 1), len(rules))
        with ThreadPoolExecutor(agents, thread_name_prefix="etl-craft-rule") as pool:
            futures = [
                pool.submit(contextvars.copy_context().run, self._run_rule, rule) for rule in rules
            ]
        outcomes: list[RuleOutcome] = []
        failures: list[str] = []
        for future in futures:
            try:
                outcomes.append(future.result())
            except _RuleFailedError as failure:
                failures.append(str(failure))
        if failures:
            raise HandlerError(
                f"{len(failures)} of {len(rules)} business rule(s) failed in wave "
                f"SEQUENCE_NUMBER={number}: " + "; ".join(failures)
            )
        return outcomes

    def _run_rule(self, checked: _Rule) -> RuleOutcome:
        lock = locks.business_rule(checked.rule.business_rule_id, checked.rule.business_rule_name)
        with lock.hold(self.store):
            try:
                return self._check_locked(checked)
            except _RuleFailedError as error:
                # This failure cannot publish flags; release without cancelling sibling reads.
                failure = error
        raise failure

    def _check_locked(self, checked: _Rule) -> RuleOutcome:
        rule = checked.rule
        binding = self.store.begin_rule(rule.business_rule_id)
        if binding.already_succeeded and not (self.context.force or self.context.rerun):
            logger.info(
                "rule %s already succeeded under this task run; not run again",
                rule.business_rule_name,
            )
            copied = self._recorded_rejects(checked, binding.flagged) if checked.copies else None
            return RuleOutcome(failing=binding.flagged, skipped=True, rejected=copied)
        if rule.business_rule_level == BusinessRuleLevel.TABLE:
            return self._table(checked, binding.business_rule_run_id)
        started = time.monotonic()
        step = "prepare"
        try:
            step = "read the table's columns"
            scope, versions, columns = self._scopes(checked)
            step = "find the keys that break the rule"
            failing, in_scope, returned, dropped = self._keys(checked, scope)
            active = self.store.rule_keys(rule.business_rule_id)
            new = sorted(failing - active)
            step = "find the flagged keys that now pass"
            outside = active - in_scope
            every_row = self.context.force or self.context.full_refresh
            gone = outside if every_row else self._gone(checked, versions, outside)
            passing = sorted(((active & in_scope) - failing) | gone)
            rejected = None
            if checked.copies:
                # Before the flags, so that a rule never ends SUCCESS without its copies.
                step = f"copy the rejected rows to {checked.table}__rejects"
                key, keys = self._text_key(checked), tuple(sorted(failing))
                rejected = self.rejects.replace(
                    BrokenRows(rule.business_rule_name, checked.table, columns, scope, key, keys)
                )
            step = "record the flags"
            self.store.end_rule(
                RuleEnding(
                    rule.business_rule_id,
                    binding.business_rule_run_id,
                    RunStatus.SUCCESS,
                    tuple(sorted(failing)),
                    tuple(passing),
                )
            )
        except Exception as error:
            end_failure = self._record_failed_rule(checked, binding.business_rule_run_id)
            cause = getattr(error, "orig", None) or error
            detail = str(cause).strip().splitlines()[0] if str(cause).strip() else repr(cause)
            logger.error(
                "rule %s on %s: %s failed: %s%s",
                rule.business_rule_name,
                checked.table,
                step,
                detail,
                end_failure,
            )
            raise _RuleFailedError(
                f"{rule.business_rule_name} on {checked.table}: {step} failed: "
                f"{type(cause).__name__}: {detail}{end_failure}"
            ) from error
        outcome = RuleOutcome(
            rule.business_rule_id,
            returned,
            dropped,
            len(new),
            len(failing),
            len(passing),
            len(gone),
            rejected=rejected,
        )
        _log_outcome(checked, outcome, new, time.monotonic() - started)
        return outcome

    def _recorded_rejects(self, checked: _Rule, flagged: int) -> int:
        """Count what a rule that an earlier attempt finished rejected."""
        if not flagged:
            return 0
        return self.rejects.recorded(checked.table, checked.rule.business_rule_name)

    def _table(self, checked: _Rule, run_id: int) -> RuleOutcome:
        rule = checked.rule
        label = (
            f"business rule {rule.business_rule_name!r} on task "
            f"{self.context.pipeline_code}.{self.context.task_code}"
        )
        try:
            scoped = expand_scope(rule.business_rule_sql, "") != rule.business_rule_sql
            scope = self._scopes(checked)[0] if scoped else "1=0"
            result = table_query(checked, self.context, self.warehouse, scope)
            assert result is not None
            rejected = result.run_status(rule.business_rule_type) == RunStatus.FAILED
            self.store.end_rule(
                RuleEnding(
                    rule.business_rule_id,
                    run_id,
                    RunStatus.FAILED if rejected else RunStatus.SUCCESS,
                    passed=result.passed,
                    observed=result.observed,
                    detail=result.detail,
                )
            )
        except Exception as error:
            # The worker boundary records malformed outputs and warehouse failures before failing.
            message = (
                f"{label}: query failed: {error}; correct BUSINESS_RULE_SQL or {checked.table} "
                "and retry"
            )
            logger.error("%s", message)
            recorded = (
                message
                if len(message) <= RULE_TEXT_LIMIT
                else (
                    f"business rule {rule.business_rule_id} on task {self.context.task_id}: "
                    f"query failure diagnostic length={len(message)} "
                    f"exceeds DETAIL limit={RULE_TEXT_LIMIT}; "
                    "see the full attempt log, correct BUSINESS_RULE_SQL and retry"
                )
            )
            end_failure = self._record_failed_rule(checked, run_id, detail=recorded)
            raise _RuleFailedError(f"{message}{end_failure}") from error
        logger.info(
            "%s: PASSED=%s OBSERVED=%s DETAIL=%s",
            label,
            result.passed,
            result.observed,
            result.detail,
        )
        if rejected:
            raise _RuleFailedError(
                f"{label}: returned PASSED=N OBSERVED={result.observed!r} "
                f"DETAIL={result.detail!r}; correct the failing data and retry"
            )
        return RuleOutcome(rule_id=rule.business_rule_id, result=result)

    def _record_failed_rule(
        self, checked: _Rule, rule_run_id: int, *, detail: str | None = None
    ) -> str:
        """Record a failed rule run, returning failure text if the Engine DB write fails."""
        try:
            self.store.end_rule(
                RuleEnding(
                    checked.rule.business_rule_id,
                    rule_run_id,
                    RunStatus.FAILED,
                    detail=detail,
                )
            )
        except (SQLAlchemyError, EtlCraftError) as error:
            # The rule already failed; log and attach the audit-write failure so reconcile ends it.
            cause = getattr(error, "orig", None) or error
            summary = str(cause).strip().splitlines()[0] if str(cause).strip() else repr(cause)
            logger.error(
                "rule %s (business_rule_run_id=%d) on %s: failed to record FAILED rule run: %s",
                checked.rule.business_rule_name,
                rule_run_id,
                checked.table,
                summary,
            )
            return (
                f"; failed to record FAILED rule run business_rule_run_id={rule_run_id}: "
                f"{type(cause).__name__}: {summary}"
            )
        return ""

    def _scopes(self, checked: _Rule) -> tuple[str, str, tuple[str, ...]]:
        """Predicates for this run and for key existence across runs, and the table's columns."""
        table = self._relation(checked)
        rows = self._query(f"SELECT * FROM {table} WHERE 1 = 0", keys=True)
        names = tuple(str(name) for name in rows)
        columns = {name.lower() for name in names}
        if "pipeline_id" in self.scope and "pipeline_id" not in columns:
            raise HandlerError(
                f"{checked.table} has no PIPELINE_ID column; PIPELINE_RUN_ID_FILTER="
                f"{RunFilter.SINCE_LAST_SUCCESS} finds the rows of this pipeline's runs by it; "
                "add the column and fill it with $$pipeline_id, or run the task with --force "
                "to check every row"
            )
        if "active_flag" in columns:
            versions = "t.ACTIVE_FLAG = 'Y'"
            return f"{self.scope} AND {versions}", versions, names
        return self.scope, "1=1", names

    def _text_key(self, checked: _Rule) -> str:
        """Return the table's key as text."""
        column = checked.rule.business_rule_key_column
        assert column is not None
        return self._as_key(checked, key_identifier(column, self.dialect.sqlglot_dialect))

    def _as_key(self, checked: _Rule, expression: str) -> str:
        """Render a key as text; a generic warehouse's text column is compared as it is."""
        if self.dialect.standard_sql:
            with self.warehouse.connect() as conn:
                text_columns = self.dialect.text_columns(conn, checked.table)
            if (checked.rule.business_rule_key_column or "").lower() in text_columns:
                return expression
        return self.dialect.as_text(expression)

    def _relation(self, checked: _Rule) -> str:
        table = warehouse_relation(self.context.config, checked.table)
        return table_identifier(table, self.dialect.sqlglot_dialect)

    def _gone(self, checked: _Rule, versions: str, candidates: set[str]) -> set[str]:
        """Look up only outstanding flags whose keys were outside this run."""
        table, key = self._relation(checked), self._text_key(checked)
        gone = candidates.copy()
        for batch in bind_batches(sorted(candidates)):
            rows = self._query(existing_flag_keys(table, key, versions, batch))
            gone.difference_update(str(row[0]) for row in rows)
        return gone

    def _keys(self, checked: _Rule, scope: str) -> tuple[set[str], set[str], int, int]:
        """Evaluate the rule once and intersect its distinct text keys with scoped keys."""
        rule = checked.rule
        result_key = self._as_key(checked, check_output(checked, self.context, self.warehouse))
        dialect = self.dialect.sqlglot_dialect
        table = warehouse_relation(self.context.config, checked.table)
        key = self._text_key(checked)
        prefix = rule_namespace(rule.business_rule_sql)
        rows = prefix + "scope"
        query = expand_scope(rule.business_rule_sql, rows)

        sql = (
            f"WITH {scope_cte(table, scope, rows, dialect)}, "
            f"{prefix}returned AS {as_subquery(query)}, "
            f"{prefix}keys AS (SELECT {result_key} AS rule_key, COUNT(*) AS occurrences "
            f"FROM {prefix}returned GROUP BY {result_key}), "
            f"{prefix}scope_keys AS (SELECT DISTINCT {key} AS rule_key FROM {rows}) "
            f"SELECT rule_key, occurrences, 0 AS in_scope FROM {prefix}keys "
            f"UNION ALL SELECT rule_key, 0 AS occurrences, 1 AS in_scope FROM {prefix}scope_keys"
        )
        found: dict[str, int] = {}
        in_scope: set[str] = set()
        returned = nulls = 0
        for rule_key, occurrences, scoped in self._query(sql):
            returned += int(occurrences)
            if rule_key is None:
                nulls += int(occurrences)
            elif scoped:
                in_scope.add(str(rule_key))
            else:
                found[str(rule_key)] = int(occurrences)
        if nulls:
            raise HandlerError(
                f"business rule {rule.business_rule_name!r}: returned {nulls} NULL key(s) in "
                f"BUSINESS_RULE_KEY_COLUMN={rule.business_rule_key_column!r}; expected non-NULL "
                "target row keys; correct BUSINESS_RULE_SQL to return a key for every flagged row"
            )
        dropped = sum(count for key, count in found.items() if key not in in_scope)
        return found.keys() & in_scope, in_scope, returned, dropped

    def _query(self, sql: str | TextClause, *, keys: bool = False) -> list[Any]:
        """Return the rows ``sql`` selects, or with ``keys`` the names of its columns."""
        logger.debug("%s", sql)
        statement = text(sql) if isinstance(sql, str) else sql
        try:
            with self.warehouse.connect() as conn:
                result = conn.execute(
                    statement,
                    {
                        "pipeline_id": self.context.pipeline_id,
                        "pipeline_run_id": self.context.pipeline_run_id,
                        "task_run_id": self.context.task_run_id,
                    },
                )
                try:
                    if keys:
                        assert result.cursor is not None
                        # As the warehouse spells them: keys() lowers Snowflake's ORDER_ID.
                        return [column[0] for column in result.cursor.description]
                    return [tuple(row) for row in result]
                finally:
                    result.close()
        except SQLAlchemyError:
            logger.error("the failing statement was:\n%s", sql)
            raise


def table_query(
    checked: _Rule, context: TaskContext, warehouse: Engine, scope: str | None
) -> TableRuleResult | None:
    """Probe output columns or read at most two rows to enforce the table contract."""
    rule = checked.rule
    label = (
        f"business rule {rule.business_rule_name!r} on task "
        f"{context.pipeline_code}.{context.task_code}"
    )
    prefix = rule_namespace(rule.business_rule_sql)
    rows = prefix + "scope"
    dialect = warehouse_dialect(context.config)
    table = warehouse_relation(context.config, checked.table)
    query = expand_scope(rule.business_rule_sql, rows)
    sql = (
        f"WITH {scope_cte(table, scope or '1=0', rows, dialect.sqlglot_dialect)} "
        f"SELECT * FROM {as_subquery(query)} {prefix}output "
    )
    sql += "WHERE 1=0" if scope is None else dialect.limit(2)
    with (
        warehouse.connect() as conn,
        conn.execute(
            text(sql),
            {
                "pipeline_id": context.pipeline_id,
                "pipeline_run_id": context.pipeline_run_id,
                "task_run_id": context.task_run_id,
            },
        ) as result,
    ):
        columns = list(result.keys())
        if problem := table_columns_problem(columns):
            raise SqlGuardError(f"{label}: query {problem}")
        if scope is None:
            return None
        found = result.fetchmany(2)
    if len(found) != 1:
        raise HandlerError(
            f"{label}: query returned {'at least ' if found else ''}{len(found)} rows; "
            "expected exactly one; return one aggregate result in BUSINESS_RULE_SQL"
        )
    values = dict(zip((name.upper() for name in columns), found[0], strict=True))
    return table_result(values["PASSED"], values.get("OBSERVED"), values.get("DETAIL"), label)
