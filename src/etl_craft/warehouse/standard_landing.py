"""Screen a script's rows in Python, where a generic warehouse could not do it in SQL."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Connection

from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import SqlGuardError
from etl_craft.core.landing import LandingWrite
from etl_craft.core.load_rules import (
    ColumnKind,
    ColumnTypeInfo,
    LoadRuleCount,
    classify_type,
    resolve_rule,
)
from etl_craft.dialects.warehouse.base import WarehouseDialect
from etl_craft.dialects.warehouse.standard_rules import rule_problems
from etl_craft.warehouse.landing_values import typed_value
from etl_craft.warehouse.screening import EXAMPLES, failed_checks
from etl_craft.warehouse.standard_insert import RefusedValue, Row, insert_rows

Hit = tuple[str, LoadProblem, LoadAction, str]
"""A problem found in a row: its column, the action its rule takes, and the reason."""

NOT_TEXT = frozenset({ColumnKind.BINARY, ColumnKind.COMPLEX})

_suitable: set[tuple[int, str]] = set()
"""The task runs, by id and schema, whose database this process has tried."""


@dataclass(frozen=True)
class StagedRows:
    """What screening found: the rows read and rejected, what each rule did, and the reasons."""

    source: int
    rejected: int
    counts: tuple[LoadRuleCount, ...]
    reasons: list[tuple[str, str, int]]


@dataclass(frozen=True)
class _Column:
    """A declared column and the actions its load rules take."""

    name: str
    kind: str
    info: ColumnTypeInfo
    actions: Mapping[LoadProblem, LoadAction]
    empty_text: bool
    required: bool


def refuse_unsuitable(
    conn: Connection, dialect: WarehouseDialect, write: LandingWrite, label: str
) -> None:
    """Refuse load rules standard SQL cannot apply, and a database that cannot undo a load."""
    if problems := rule_problems(write.load_rules):
        raise SqlGuardError(f"{label}: " + "; ".join(problems))
    schema = dialect.relation(write.contract.target).split(".")[0]
    if (write.task_run_id, schema) in _suitable:
        return
    if problem := dialect.unsuitable(conn.engine, schema):
        raise SqlGuardError(f"{label}: {problem}")
    _suitable.add((write.task_run_id, schema))


def stage_rows(
    conn: Connection,
    dialect: WarehouseDialect,
    write: LandingWrite,
    chunks: Iterable[list[tuple[object, ...]]],
    label: str,
    tables: tuple[str, str],
) -> StagedRows:
    """Load the rows that fit, and the text of those a rule rejects, into two work tables."""
    columns = _columns(conn, dialect, write)
    names = tuple(column.name for column in columns)
    kept_table, reject_table = tables
    _create(conn, dialect, kept_table, [(column.name, column.kind) for column in columns])
    storage = dialect.text_storage()
    outcome = ("etl_action", "etl_reason", "etl_column")
    _create(
        conn,
        dialect,
        reject_table,
        [*((name, storage) for name in names), *((name, "VARCHAR(1000)") for name in outcome)],
    )
    source = 0
    found: Counter[Hit] = Counter()
    changed: Counter[Hit] = Counter()
    sample = ""
    for chunk in chunks:
        kept: list[Row] = []
        positions: list[int] = []
        rejects: list[Row] = []
        for values in chunk:
            source += 1
            typed = [
                typed_value(value, column.info, label, source, column.name)
                for value, column in zip(values, columns, strict=True)
            ]
            fitted, hit, changes = _screen(typed, columns)
            if hit is None:
                changed.update(changes)
                kept.append(fitted)
                positions.append(source)
                continue
            found[hit] += 1
            if hit[2] == LoadAction.REJECT:
                texts = [_shown(value) for value in typed]
                rejects.append([*texts, hit[2].value, hit[3], hit[0]])
            elif not sample:
                value = typed[names.index(hit[0])]
                sample = "" if value is None else f" (sample value: {str(value)[:80]!r})"
        if any(hit[2] == LoadAction.FAIL for hit in found):
            continue  # Nothing will be written; read on to count every failing row.
        if refused := insert_rows(conn, dialect, kept_table, names, kept):
            raise _refused(refused, label, positions[refused.row], columns)
        if refused := insert_rows(conn, dialect, reject_table, (*names, *outcome), rejects):
            raise SqlGuardError(
                f"{label}: could not set a rejected row aside in {reject_table}: {refused.detail}; "
                "expected the warehouse to store its values as text; remove the characters it "
                "refuses in the script"
            )
    counts = _counted(found) + _counted(changed)
    rejected = sum(n for hit, n in found.items() if hit[2] == LoadAction.REJECT)
    if any(hit[2] == LoadAction.FAIL for hit in found):
        reasons = _common(found, LoadAction.FAIL)
        raise failed_checks(label, counts, source, sample, reasons)
    return StagedRows(source, rejected, counts, _common(found, LoadAction.REJECT))


def _columns(
    conn: Connection, dialect: WarehouseDialect, write: LandingWrite
) -> tuple[_Column, ...]:
    target, rules = write.contract.target, write.load_rules
    present = dialect.read_metadata(conn, target).columns
    required = {name.lower() for name in write.contract.not_null} | {
        str(column[0]).lower() for column in present if column[4] == "NO"
    }
    named = {
        rule.column_name.lower()
        for rule in rules
        if rule.problem == LoadProblem.EMPTY_TEXT and rule.column_name is not None
    }
    columns = []
    for name, kind in write.contract.columns:
        info = classify_type(kind)
        columns.append(
            _Column(
                name,
                kind,
                info,
                {
                    problem: resolve_rule(rules, name, problem).action
                    for problem in (
                        LoadProblem.EMPTY_TEXT,
                        LoadProblem.TEXT_TOO_LONG,
                        LoadProblem.NULL_VALUE,
                    )
                },
                info.kind not in NOT_TEXT
                and (info.kind != ColumnKind.TEXT or name.lower() in named),
                name.lower() in required,
            )
        )
    return tuple(columns)


def _create(
    conn: Connection, dialect: WarehouseDialect, table: str, columns: list[tuple[str, str]]
) -> None:
    """Create a work table, dropping the one a killed try of the same landing left."""
    dialect.drop_scratch(conn, table)
    declared = ", ".join(f"{name} {kind}" for name, kind in columns)
    conn.execute(text(f"CREATE TABLE {table} ({declared})"))
    conn.commit()


def _screen(
    values: list[object], columns: tuple[_Column, ...]
) -> tuple[list[object], Hit | None, list[Hit]]:
    """Return the row to load, the first rule that stops it, and the values rules changed.

    A rule that fails goes before one that rejects, and a bad value before a missing one.
    """
    fitted = list(values)
    stops: list[Hit] = []
    missing: list[Hit] = []
    changes: list[Hit] = []
    for index, column in enumerate(columns):
        value = fitted[index]
        problem = _text_problem(value, column)
        if problem is not None:
            kind, reason = problem
            hit = (column.name, kind, column.actions[kind], reason)
            if hit[2] == LoadAction.SET_NULL:
                fitted[index] = None
                changes.append(hit)
            elif hit[2] == LoadAction.TRIM:
                fitted[index] = str(value)[: column.info.max_length]
                changes.append(hit)
            else:
                stops.append(hit)
                continue
        if column.required and fitted[index] is None:
            action = column.actions[LoadProblem.NULL_VALUE]
            reason = "NULL_VALUE: NULL in a NOT NULL column"
            missing.append((column.name, LoadProblem.NULL_VALUE, action, reason))
    ordered = stops + missing
    failing = (hit for hit in ordered if hit[2] == LoadAction.FAIL)
    return fitted, next(failing, ordered[0] if ordered else None), changes


def _text_problem(value: object, column: _Column) -> tuple[LoadProblem, str] | None:
    if not isinstance(value, str):
        return None
    info = column.info
    if value == "" and column.empty_text:
        return LoadProblem.EMPTY_TEXT, f"EMPTY_TEXT: empty text for {info.raw}"
    if info.kind != ColumnKind.TEXT or info.max_length is None or len(value) <= info.max_length:
        return None
    return LoadProblem.TEXT_TOO_LONG, f"TEXT_TOO_LONG: longer than {info.max_length} characters"


def _shown(value: object) -> str | None:
    """Return a rejected value as text."""
    if value is None:
        return None
    return value.hex() if isinstance(value, bytes) else str(value)


def _counted(hits: Counter[Hit]) -> tuple[LoadRuleCount, ...]:
    totals: Counter[tuple[str, LoadProblem, LoadAction]] = Counter()
    for (column, problem, action, _), n in hits.items():
        totals[column, problem, action] += n
    return tuple(LoadRuleCount(*key, totals[key]) for key in sorted(totals))


def _common(hits: Counter[Hit], action: LoadAction) -> list[tuple[str, str, int]]:
    """Return the most common reasons, as columns, reasons and row counts."""
    reasons = [(hit[0], hit[3], n) for hit, n in hits.items() if hit[2] == action]
    return sorted(reasons, key=lambda r: (-r[2], r[0], r[1]))[:EXAMPLES]


def _refused(
    refused: RefusedValue, label: str, row: int, columns: tuple[_Column, ...]
) -> SqlGuardError:
    """Name the row, column and value the database refused, in its own words."""
    column = next((c for c in columns if c.name == refused.column), None)
    if column is None:
        return SqlGuardError(
            f"{label}: row {row}: the database refused it: {refused.detail}; expected values of "
            "the types columns.csv declares; correct the row in the script"
        )
    return SqlGuardError(
        f"{label}: row {row}, column {column.name}: value={str(refused.value)[:80]!r}; expected "
        f"{column.kind}, and the database said: {refused.detail}; correct the value in the "
        "script, or the DATA_TYPE in columns.csv",
        load_rule_counts=(LoadRuleCount(column.name, _problem(column.info), LoadAction.FAIL, 1),),
    )


def _problem(info: ColumnTypeInfo) -> LoadProblem:
    """Name the problem a refused value is, by the kind of its column."""
    if info.kind in {ColumnKind.DATE, ColumnKind.TIMESTAMP}:
        return LoadProblem.BAD_DATE
    if info.kind in {ColumnKind.INTEGER, ColumnKind.DECIMAL, ColumnKind.FLOAT}:
        return LoadProblem.BAD_NUMBER
    return LoadProblem.BAD_VALUE
