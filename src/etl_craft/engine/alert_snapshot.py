"""Immutable template data captured by a committed pipeline ending."""

import json
from dataclasses import asdict, dataclass

from etl_craft.core.errors import MetadataError
from etl_craft.core.redaction import mask
from etl_craft.engine.alert_figures import RunFigures


@dataclass(frozen=True)
class EndingSnapshot:
    """The final status, statistics and bounded task table for this delivery."""

    status: str
    figures: RunFigures

    def encode(self) -> str:
        """Store template data and mask recorded errors before retaining them."""
        statistics = asdict(self.figures)
        tasks = statistics.pop("tasks")
        tasks_more = statistics.pop("tasks_more")
        return json.dumps(
            mask(
                {
                    "status": self.status,
                    "statistics": statistics,
                    "tasks": tasks,
                    "tasks_more": tasks_more,
                }
            ),
            ensure_ascii=False,
        )

    @classmethod
    def read(cls, value: str | None, event_id: str) -> "EndingSnapshot":
        """Require the committed payload for a new ending, even after a repair."""
        encoded = require_ending_snapshot(value, event_id)
        try:
            row = json.loads(encoded)
            figures = RunFigures(
                **row["statistics"], tasks=tuple(row["tasks"]), tasks_more=row["tasks_more"]
            )
            return cls(row["status"], figures)
        except (ValueError, TypeError, KeyError) as error:
            raise MetadataError(
                f"alert event {event_id!r}: invalid ending snapshot; expected the committed "
                "status and task statistics; report this as an etl-craft defect"
            ) from error


def require_ending_snapshot(value: str | None, event_id: str) -> str:
    """Refuse a new final delivery that has lost its template data."""
    if value is None:
        raise MetadataError(
            f"alert event {event_id!r}: ending snapshot is NULL; expected the committed status "
            "and task statistics; report this as an etl-craft defect"
        )
    return value
