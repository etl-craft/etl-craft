"""Work tables of a generic warehouse: a task's SELECT, loaded with the types its target declares.

Work tables are recorded in the Engine DB before they are created, so the next try drops what a
killed one left.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

from etl_craft.core.enums import SqlAction, YesNo
from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import SqlGuardError
from etl_craft.core.faults import fault_point
from etl_craft.core.load_rules import (
    ColumnKind,
    LoadRuleCount,
    classify_type,
    composite_duplicate_key_problem,
)
from etl_craft.core.rule_flags import KEY_CAP, too_many_keys
from etl_craft.core.text import as_subquery
from etl_craft.dialects.warehouse.generic import GenericWarehouse
from etl_craft.handlers.registry import HandlerResult
from etl_craft.handlers.sql.context import ActionContext
from etl_craft.handlers.sql.protection import exists
from etl_craft.handlers.sql.rejects import save
from etl_craft.handlers.sql.session import Session
from etl_craft.handlers.sql.spec import MERGES
from etl_craft.handlers.sql.standard_erasure import drop_erased
from etl_craft.handlers.sql.tables import (
    ENGINE_COLUMNS,
    check_column_names,
    check_target_audit,
    protected_shape_error,
)
from etl_craft.handlers.sql.upload_controls import is_upload_control
from etl_craft.handlers.sql.watermarks import record_range
from etl_craft.warehouse.screening import (
    ScreenMod,
    ScreenShape,
    build_screening_sql,
    collect_counts,
    exceeded_limits,
    fail_error,
    failed_checks,
    over_limit_error,
)
from etl_craft.warehouse.standard_insert import insert_rows

OUTCOME = {
    "etl_action": "VARCHAR(10)",
    "etl_problem": "VARCHAR(30)",
    "etl_column": "VARCHAR(1000)",
    "etl_reason": "VARCHAR(1000)",
}
"""What a screened row's work table says about it: the rule that acted, and why."""


@dataclass(frozen=True)
class Staged:
    """The rows to write, in a work table, and what the load rules did to the others."""

    table: str
    names: list[str]
    """The target's columns; the work table may also have LOCK_LEVEL and BLANK_COLUMNS."""
    types: tuple[tuple[str, str], ...]
    source: int
    rejected: int | None = None
    counts: tuple[LoadRuleCount, ...] = ()

    @property
    def rows(self) -> int:
        """Return how many rows are left to write."""
        return self.source - (self.rejected or 0)

    def result(self, **counts: int | None) -> HandlerResult:
        """Return the action's ``counts`` with the stage's own."""
        found: dict[str, Any] = dict(counts)
        return HandlerResult(
            source_count=self.source,
            reject_count=self.rejected,
            load_rule_counts=self.counts,
            **found,
        )


def create_work_table(session: Session, suffix: str, ddl: str) -> str:
    """Record, then create, a work table; ``{table}`` in ``ddl`` is its name."""
    name = session.scratch(suffix)
    assert session.protection_store is not None
    session.protection_store.record_scratch_leftover(session.target, name, dropped=False)
    session.run(ddl.replace("{table}", name), step=f"create work table {name}")
    return name


def create_stage(session: Session, types: Sequence[tuple[str, str]], suffix: str = "stage") -> str:
    """Create an empty work table with ``types``, and commit it."""
    columns = ", ".join(f"{name} {kind}" for name, kind in types)
    table = create_work_table(session, suffix, f"CREATE TABLE {{table}} ({columns})")
    session.conn.commit()
    return table


def flagged_keys(session: Session, keys: Sequence[str]) -> str:
    """Put a rule's flagged keys in a work table, and return the query that reads them.

    The standard's VALUES list is missing from several databases, and so is one way to write a
    backslash in a literal.
    """
    if session.action == SqlAction.CREATE_VIEW:
        raise SqlGuardError(
            f"CREATE_VIEW {session.target}: $$rule_flags is not available in a view on a generic "
            "warehouse, where its keys are in a work table for the length of the task; write the "
            "filtered rows to a table instead"
        )
    if len(keys) > KEY_CAP:
        raise too_many_keys("$$rule_flags", str(len(keys)))
    table = create_stage(session, [("rule_key", session.dialect.text_storage())], "rule_flags")
    if refused := insert_rows(
        session.conn, session.dialect, table, ["rule_key"], [(key,) for key in keys]
    ):
        raise SqlGuardError(
            f"{session.action} {session.target}: the database refused the flagged key "
            f"{refused.value!r}: {refused.detail}; expected text it can store"
        )
    return f"SELECT rule_key FROM {table}"


def drop_work_tables(session: Session) -> None:
    """Drop every work table; one that cannot be dropped stays recorded for the next try."""
    assert session.protection_store is not None
    for name in list(session.scratch_tables):
        if session.drop_scratch(name):
            session.protection_store.record_scratch_leftover(session.target, name, dropped=True)
    session.scratch_tables.clear()


def select_columns(session: Session, action: ActionContext) -> list[str]:
    """Return the SELECT's column names, without its rows."""
    found = session.run(
        f"SELECT * FROM {as_subquery(action.select_sql)} etl_src WHERE 1 = 0",
        step="read the SELECT's columns",
    )
    names = list(map(str, found.keys()))
    check_column_names(session, names)
    return names


def fill_stage(session: Session, action: ActionContext, stage: str, returned: list[str]) -> None:
    """Load the SELECT once into its work table, and commit it.

    ``returned`` are the SELECT's columns in its order: the SELECT is the INSERT's own query, so
    the database gives a bare NULL the column's type.
    """
    session.run(
        f"INSERT INTO {stage} ({', '.join(returned)}) {as_subquery(action.select_sql)}",
        step="stage the SELECT",
    )
    drop_erased(session, stage)
    session.conn.commit()
    _record_range(session, action, stage)


def _record_range(session: Session, action: ActionContext, table: str) -> None:
    if action.task.watermark is not None:
        record_range(session, table, action.task.watermark, action.context, action.store)


def declared_stage(session: Session, action: ActionContext) -> Staged:
    """Stage the SELECT with the declared types; the target must match the contract exactly."""
    check_target_audit(session, action.task.action)
    assert action.state is not None
    declared = [(name, data_type) for name, data_type, _ in action.state.declared]
    label = f"{session.action} {session.target}"
    if not declared:
        raise SqlGuardError(
            f"{label}: the target has no active columns in columns.csv; a generic warehouse "
            "checks every target against them: declare its columns (COLUMN_NAME, DATA_TYPE, "
            "COLUMN_POSITION) and deploy"
        )
    selected = select_columns(session, action)
    returned = {name.lower() for name in selected}
    names = [name for name, _ in declared]
    if action.task.action in MERGES:
        # A merge reads LOCK_LEVEL and BLANK_COLUMNS, but never writes them.
        storage = session.dialect.text_storage()
        declared += [(name, storage) for name in selected if is_upload_control(name)]
    known = {name.lower() for name, _ in declared}
    if extra := sorted(returned - known):
        raise SqlGuardError(
            f"{label}: the SELECT returns {', '.join(extra)}, which columns.csv does not declare "
            "for the target; declare them there and deploy, or remove them from the SELECT"
        )
    if missing := sorted(known - returned):
        raise SqlGuardError(
            f"{label}: columns.csv declares {', '.join(missing)}, which the SELECT does not "
            "return; return them (NULL if need be), or set their EC_ACTIVE_FLAG to N"
        )
    if unknown := [key for key in action.task.merge_key if key.lower() not in known]:
        raise SqlGuardError(
            f"{label}: MERGE_KEY names {', '.join(unknown)}, which the SELECT does not return; "
            "return them or correct MERGE_KEY"
        )
    stage = create_stage(session, declared)
    _match_target(session, action, stage, names)
    if action.task.load_rules:
        return replace(_screened(session, action, stage, declared), names=names)
    fill_stage(session, action, stage, selected)
    source = session.count(f"SELECT COUNT(*) FROM {stage}", step="source rows")
    _refuse_long_text(session, stage, declared, source)
    return Staged(stage, names, tuple(declared), source)


def _match_target(session: Session, action: ActionContext, stage: str, names: list[str]) -> None:
    """Compare the target with the stage, which the database built from the same contract."""
    wanted = {name.lower(): kind for name, kind in session.columns(stage)}
    target = {name.lower(): kind for name, kind in session.target_columns()}
    label = f"{session.action} {session.target}"
    if unknown := [n for n in target if n not in wanted and n not in ENGINE_COLUMNS]:
        raise SqlGuardError(
            f"{label}: the table has column(s) {', '.join(unknown)} that columns.csv does not "
            "declare; declare them there and deploy, or drop them from the table"
        )
    for name in names:
        found = target.get(name.lower())
        if found is not None and found != wanted[name.lower()]:
            raise SqlGuardError(
                f"{label}: column {name} is {found} in the table, but columns.csv declares a "
                f"type this database stores as {wanted[name.lower()]}; correct DATA_TYPE in "
                "columns.csv, or change the column in the table"
            )
    added = [name for name in names if name.lower() not in target]
    if not added:
        return
    if not action.task.schema_evolution:
        raise SqlGuardError(
            f"{label}: columns.csv declares column(s) {', '.join(added)} that the table does not "
            "have; set SCHEMA_EVOLUTION=true to add them"
        )
    if any(name.lower() != "upload_id" for name in added) and exists(session):
        raise protected_shape_error(session.target, added)
    assert action.state is not None
    types = {name: kind for name, kind, _ in action.state.declared}
    for name in added:
        session.add_column(session.target, name, types[name])
    session.conn.commit()


def _refuse_long_text(
    session: Session, stage: str, declared: Sequence[tuple[str, str]], source: int
) -> None:
    """Refuse text longer than declared: some databases do not enforce the length themselves."""
    lengths = [
        (name, info.max_length)
        for name, kind in declared
        if (info := classify_type(kind)).kind == ColumnKind.TEXT and info.max_length is not None
    ]
    if not lengths:
        return
    sums = ", ".join(
        f"COUNT(CASE WHEN CHAR_LENGTH({name}) > {length} THEN 1 END)" for name, length in lengths
    )
    row = session.run(f"SELECT {sums} FROM {stage}", step="text longer than declared").one()
    found = [(name, length, int(n)) for (name, length), n in zip(lengths, row, strict=True) if n]
    if not found:
        return
    raise failed_checks(
        f"{session.action} {session.target}",
        tuple(
            LoadRuleCount(name, LoadProblem.TEXT_TOO_LONG, LoadAction.FAIL, n)
            for name, _, n in found
        ),
        source,
        "",
        [(name, f"TEXT_TOO_LONG: longer than {size} characters", n) for name, size, n in found],
    )


# Load rules


def _screened(
    session: Session, action: ActionContext, stage: str, declared: list[tuple[str, str]]
) -> Staged:
    """Load the SELECT through the task's load rules; fill ``stage`` with the rows that fit."""
    task = action.task
    label = f"{session.action} {session.target}"
    names = [name for name, _ in declared]
    checked, rows, mods = _checked(session, action, stage, declared)
    _record_range(session, action, checked)
    source = session.count(f"SELECT COUNT(*) FROM {checked}", step="source rows")
    counts = collect_counts(session.run, checked, mods)
    rejected = sum(c.row_count for c in counts if c.action == LoadAction.REJECT)
    if any(c.action == LoadAction.FAIL for c in counts):
        raise fail_error(session.run, session.dialect, label, rows, counts, source)
    over = exceeded_limits(task.load_rules, counts, source)
    written = "nothing was written"
    if not (over and task.skip_rejects_over_limit):
        # Committed by themselves, before the target's own transaction.
        rejects = save(session, rows, names, rejected, action.stamp)
        session.conn.commit()
        fault_point("sql.standard.after_rejects")
        written = f"the target was not written; the rows are in {rejects}"
    if over:
        raise over_limit_error(
            session.run, session.dialect, label, rows, over, (source, counts, written)
        )
    listed = ", ".join(names)
    session.run(
        f"INSERT INTO {stage} ({listed}) SELECT {listed} FROM {checked} WHERE etl_action IS NULL",
        step="keep the rows that fit",
    )
    session.conn.commit()
    return Staged(stage, names, tuple(declared), source, rejected, counts)


def _checked(
    session: Session, action: ActionContext, stage: str, declared: list[tuple[str, str]]
) -> tuple[str, str, list[ScreenMod]]:
    """Load the SELECT once, each row with its converted values, its own text and its outcome.

    Returns the work table, the relation that names the original text like the columns, and the
    marks of values that a rule changed.
    """
    task, dialect = action.task, session.dialect
    names = [name for name, _ in declared]
    body, _, mods = build_screening_sql(
        dialect,
        session.conn,
        as_subquery(action.select_sql),
        task.load_rules,
        _shape(session, action, stage, declared),
        dedupe_order=task.dedupe_order,
    )
    marks = [alias for alias, _, _, _, _ in mods]
    kept = [f"etl_raw_{i}" for i in range(len(names))]
    storage = dialect.text_storage()
    checked = create_stage(
        session,
        [
            *declared,
            *((column, storage) for column in kept),
            *OUTCOME.items(),
            *((mark, "INTEGER") for mark in marks),
        ],
        "checked",
    )
    session.run(
        f"INSERT INTO {checked} ({', '.join((*names, *kept, *OUTCOME, *marks))}) SELECT "
        + ", ".join(
            (
                *(f"etl_val_{i}" for i in range(len(names))),
                *(dialect.as_text(name) for name in names),
                *OUTCOME,
                *marks,
            )
        )
        + f" FROM ({body}) etl_rows",
        step="stage the SELECT through the load rules",
    )
    drop_erased(session, checked, {n.lower(): raw for n, raw in zip(names, kept, strict=True)})
    session.conn.commit()
    texts = ", ".join(f"{column} AS {name}" for column, name in zip(kept, names, strict=True))
    return checked, f"(SELECT {texts}, {', '.join(OUTCOME)} FROM {checked}) etl_texts", mods


def _shape(
    session: Session, action: ActionContext, stage: str, declared: Sequence[tuple[str, str]]
) -> ScreenShape:
    """Return the target's declared types, NOT NULL columns and keys, as the rules need them."""
    task, dialect = action.task, session.dialect
    assert action.state is not None
    assert isinstance(dialect, GenericWarehouse)
    for rule in task.load_rules:
        if problem := composite_duplicate_key_problem(
            task.label, rule.column_name, rule.problem, task.merge_key
        ):
            raise SqlGuardError(problem)
    types = {name.lower(): kind for name, kind in declared}
    required = session.not_null_columns(session.target) | {
        name.lower() for name, _, null in action.state.declared if null == YesNo.NO
    }
    required = (required & set(types)) - {key.lower() for key in task.merge_key}
    named = {name.lower(): name for name, _ in declared}
    return ScreenShape(
        names=list(named.values()),
        source_types=dict.fromkeys(types, "VARCHAR"),
        target_types=types,
        physical_types=session.column_types(session.target),
        not_null=required,
        keys=[named[key.lower()] for key in task.merge_key],
        kept_from=session.relation if task.preserve_target and required else None,
        casts=dialect.column_casts(session.conn, stage),
    )
