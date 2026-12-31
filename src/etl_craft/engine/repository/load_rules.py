"""Engine DB access for ``CFG_LOAD_RULES`` and ``AUD_LOAD_RULE_COUNTS``."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy.engine import Connection

from etl_craft.core.actor import current_actor
from etl_craft.core.definitions import Definition
from etl_craft.core.enums import YesNo
from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.load_rules import LoadRule, LoadRuleCount, rules_from_rows
from etl_craft.engine.queries import statement


def fetch_load_rules(
    conn: Connection, task_id: int, definition: Definition | None = None
) -> tuple[LoadRule, ...]:
    """Return active load rules for ``task_id`` from the pinned definition or Engine DB."""
    if definition is not None and "CFG_LOAD_RULES" in definition.rows:
        rows = [
            row
            for row in definition.rows["CFG_LOAD_RULES"]
            if row["task_id"] == task_id and row["active_flag"] == YesNo.YES
        ]
        return rules_from_rows(rows)
    result = conn.execute(statement(conn, "load_rules_for_task"), {"task_id": task_id})
    return rules_from_rows(dict(row._mapping) for row in result)


@dataclass(frozen=True)
class AttemptScope:
    """The run and attempt that produced a batch of load-rule counts."""

    project_id: int
    pipeline_run_id: int
    task_run_id: int
    attempt_id: int


def record_load_rule_counts(
    conn: Connection,
    scope: AttemptScope,
    counts: Iterable[LoadRuleCount],
    now: datetime | None = None,
) -> None:
    """Insert per-attempt load-rule row counts into ``AUD_LOAD_RULE_COUNTS``."""
    rows = [c for c in counts if c.row_count > 0]
    if not rows:
        return
    actor = current_actor()
    stamp = now if now is not None else datetime.now(UTC)
    query = statement(conn, "load_rule_counts_insert")
    for item in rows:
        conn.execute(
            query,
            {
                "project_id": scope.project_id,
                "pipeline_run_id": scope.pipeline_run_id,
                "task_run_id": scope.task_run_id,
                "attempt_id": scope.attempt_id,
                "column_name": item.column_name,
                "problem": item.problem.value,
                "action": item.action.value,
                "row_count": item.row_count,
                "created_by": actor.name,
                "created_by_kind": actor.kind,
                "created_at": stamp,
            },
        )


def fetch_attempt_load_rule_counts(conn: Connection, attempt_id: int) -> tuple[LoadRuleCount, ...]:
    """Return recorded load-rule counts for one attempt."""
    rows = conn.execute(statement(conn, "load_rule_counts_for_attempt"), {"attempt_id": attempt_id})
    return tuple(
        LoadRuleCount(
            column_name=str(row.column_name),
            problem=LoadProblem(str(row.problem)),
            action=LoadAction(str(row.action)),
            row_count=int(row.row_count),
        )
        for row in rows
    )


def fetch_task_run_load_rule_counts(
    conn: Connection, task_run_id: int
) -> dict[int, tuple[LoadRuleCount, ...]]:
    """Return recorded load-rule counts for every attempt of ``task_run_id``."""
    grouped: dict[int, list[LoadRuleCount]] = {}
    for row in conn.execute(
        statement(conn, "load_rule_counts_for_task_run"), {"task_run_id": task_run_id}
    ):
        grouped.setdefault(int(row.attempt_id), []).append(
            LoadRuleCount(
                column_name=str(row.column_name),
                problem=LoadProblem(str(row.problem)),
                action=LoadAction(str(row.action)),
                row_count=int(row.row_count),
            )
        )
    return {aid: tuple(items) for aid, items in grouped.items()}


def fetch_pipeline_run_load_rule_counts(
    conn: Connection, pipeline_run_id: int
) -> tuple[tuple[str, LoadRuleCount], ...]:
    """Return the latest attempt's load-rule counts per task for ``pipeline_run_id``."""
    rows = conn.execute(
        statement(conn, "load_rule_counts_for_pipeline_run"),
        {"pipeline_run_id": pipeline_run_id},
    )
    return tuple(
        (
            str(row.task_code),
            LoadRuleCount(
                column_name=str(row.column_name),
                problem=LoadProblem(str(row.problem)),
                action=LoadAction(str(row.action)),
                row_count=int(row.row_count),
            ),
        )
        for row in rows
    )
