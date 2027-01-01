"""Copy the rows that break a REJECT row rule into ``<checked table>__rejects``."""

from __future__ import annotations

import logging
import threading
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection, CursorResult, Engine

from etl_craft.config.targets import active_catalog
from etl_craft.core.binds import BIND_BATCH
from etl_craft.core.business_rules import reject_reason
from etl_craft.core.rule_flags import KEY_CAP
from etl_craft.dialects.business_rules import table_identifier
from etl_craft.dialects.warehouse.rule_rejects import (
    column_texts,
    copied_columns,
    count_rejects,
    rejected_binds,
    rejected_rows,
)
from etl_craft.engine import locks
from etl_craft.engine.task_store import TaskStore
from etl_craft.handlers.registry import TaskContext
from etl_craft.warehouse.connection import is_single_writer, warehouse_dialect
from etl_craft.warehouse.screening import RejectSaveRequest, save_rejects

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BrokenRows:
    """The rows one rule rejects: its table and columns, and the condition that finds them."""

    rule_name: str
    table: str
    columns: tuple[str, ...]
    scope: str
    text_key: str
    keys: tuple[str, ...]


@dataclass(frozen=True)
class RuleRejects:
    """Writes one task run's reject copies, one rule at a time."""

    context: TaskContext
    store: TaskStore
    warehouse: Engine
    # Rules of a wave share one lock holder, so the target lock alone does not order them.
    one_at_a_time: threading.Lock = field(default_factory=threading.Lock)

    def replace(self, rows: BrokenRows) -> int:
        """Replace this task run's copies for the rule and return how many rows it rejects."""
        context = self.context
        again = context.attempt > 1 or context.rerun or context.force
        if not rows.keys and not again:
            return 0
        with self.one_at_a_time, self._target_lock(rows.table), self.warehouse.connect() as conn:
            # A statement lists so many keys at most; without keys one pass clears old copies.
            size = BIND_BATCH if warehouse_dialect(context.config).standard_sql else KEY_CAP
            for start in range(0, max(len(rows.keys), 1), size):
                self._save(conn, rows, rows.keys[start : start + size], clear=start == 0)
            count = self._count(conn, rows.table, rows.rule_name) if rows.keys else 0
            conn.commit()
        return count

    def recorded(self, table: str, rule_name: str) -> int:
        """Count the copies an earlier attempt of this task run made for the rule."""
        with self.warehouse.connect() as conn:
            return self._count(conn, table, rule_name)

    def _target_lock(self, table: str) -> AbstractContextManager[None]:
        """Keep loads, purges and erasures of the table away from its reject table.

        A single-writer warehouse is already reserved for this task. Waiting there for a target
        whose holder waits for the warehouse would block both.
        """
        config = self.context.config
        if is_single_writer(config):
            return nullcontext()
        return locks.target(table, active_catalog(config)).hold(self.store)

    def _save(
        self, conn: Connection, rows: BrokenRows, keys: tuple[str, ...], *, clear: bool
    ) -> None:
        dialect = warehouse_dialect(self.context.config)
        names = copied_columns(rows.columns, dialect)
        source = table_identifier(dialect.relation(rows.table), dialect.sqlglot_dialect)
        reason = reject_reason(rows.rule_name)
        texts = column_texts(conn, dialect, source, names)
        binds = rejected_binds(dialect, reason, keys)
        present = dialect.read_metadata(conn, f"{rows.table}__rejects").columns

        def run_query(
            sql: str, params: Mapping[str, object] | None = None, *, step: str
        ) -> CursorResult[Any]:
            logger.debug("%s:\n%s", step, sql)
            return conn.execute(text(sql), {**binds, **(params or {})})

        save_rejects(
            RejectSaveRequest(
                dialect=dialect,
                target=rows.table,
                checked=rejected_rows(
                    dialect, source, texts, reason, (rows.scope, rows.text_key, keys)
                ),
                names=names,
                rejected=len(keys),
                stamp={
                    "pipeline_run_id": self.context.pipeline_run_id,
                    "pipeline_id": self.context.pipeline_id,
                    "task_run_id": self.context.task_run_id,
                    "now": datetime.now(UTC),
                    "updated_by": self.context.writer,
                },
                task_run_id=self.context.task_run_id,
                existing_columns={str(column[0]).lower() for column in present},
                run_query=run_query,
                create_side_table=lambda table, sql: dialect.backup_table(
                    conn, table, f"({sql}) etl_src"
                ),
                clear=clear,
                reason=reason,
            )
        )

    def _count(self, conn: Connection, table: str, rule_name: str) -> int:
        rejects = warehouse_dialect(self.context.config).relation(f"{table}__rejects")
        statement = text(count_rejects(rejects))
        found = conn.execute(
            statement,
            {"task_run_id": self.context.task_run_id, "reject_reason": reject_reason(rule_name)},
        )
        return int(found.scalar_one())
