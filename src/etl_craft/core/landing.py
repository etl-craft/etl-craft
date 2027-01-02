"""Declared landing contracts and the exact fan-out item allowed to replace rows."""

from contextvars import ContextVar
from dataclasses import dataclass, field
from threading import Lock

from etl_craft.core.load_rules import LoadRule, LoadRuleCount, sum_load_rule_counts


@dataclass(frozen=True)
class LandingContract:
    """An admitted task owns one target with explicitly declared business types."""

    task_id: int
    target: str
    columns: tuple[tuple[str, str], ...]
    not_null: tuple[str, ...] = ()


DeclaredColumn = tuple[str, str, str | None]
"""A contract column: its name, declared type and ``NULLABLE_FLAG`` (None when undeclared)."""

current_item: ContextVar[tuple[int, str] | None] = ContextVar("landing_item", default=None)


@dataclass(frozen=True)
class LandingWrite:
    """The immutable provenance and ownership of one landing publication."""

    contract: LandingContract
    pipeline_id: int
    pipeline_run_id: int
    task_run_id: int
    item_key: str | None
    load_rules: tuple[LoadRule, ...] = ()
    skip_rejects_over_limit: bool = False
    label: str = ""
    updated_by: str = "etl-craft"


@dataclass(frozen=True)
class LandingResult:
    """Published count, rejected count, and load-rule counts from one ``replace_landing`` call."""

    landed: int
    rejected: int = 0
    load_rule_counts: tuple[LoadRuleCount, ...] = ()
    has_rules: bool = False


@dataclass
class LandingStats:
    """Thread-safe accumulator owned by the Python handler for ``replace_landing`` calls."""

    _lock: Lock = field(default_factory=Lock)
    _items: dict[str | None, tuple[tuple[LoadRuleCount, ...], int]] = field(default_factory=dict)
    _has_rules: bool = False

    def record(
        self,
        counts: tuple[LoadRuleCount, ...],
        *,
        rejected: int,
        has_rules: bool,
        item_key: str | None = None,
    ) -> None:
        """Store one landing call's counts and rejects, replacing any prior retry of the item."""
        with self._lock:
            self._items[item_key] = (counts, rejected)
            if has_rules:
                self._has_rules = True

    def counts(self) -> tuple[LoadRuleCount, ...]:
        """Return summed load-rule counts across the latest call per item."""
        with self._lock:
            return sum_load_rule_counts(
                count for item_counts, _ in self._items.values() for count in item_counts
            )

    def rejected(self) -> int | None:
        """Return total rejected rows across the latest call per item, or ``None`` if no rules."""
        with self._lock:
            total = sum(rej for _, rej in self._items.values())
            if not self._has_rules and total == 0:
                return None
            return total


GENERATED_COLUMNS = frozenset(
    {
        "ec_pipeline_id",
        "ec_pipeline_run_id",
        "ec_task_run_id",
        "ec_row_id",
        "ec_created_at",
        "ec_updated_at",
        "ec_landing_task_id",
        "ec_item_key",
        "ec_created_by",
        "ec_updated_by",
    }
)
