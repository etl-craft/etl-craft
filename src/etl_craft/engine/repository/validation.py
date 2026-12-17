"""What ``validate`` reads: every active task, and every active dependency with its upstream."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Boolean
from sqlalchemy.engine import Connection

from etl_craft.core.conditions import Scope, edge_kind, parse, pipeline_edge_kind
from etl_craft.core.enums import EdgeKind
from etl_craft.core.errors import ConditionError
from etl_craft.engine.queries import statement


@dataclass(frozen=True)
class ActiveTask:
    """An active task of an active pipeline."""

    task_id: int
    pipeline_id: int
    pipeline_code: str
    task_code: str
    handler: str
    refresh_type: str

    @property
    def label(self) -> str:
        """``PIPELINE_CODE.TASK_CODE``."""
        return f"{self.pipeline_code}.{self.task_code}"


def fetch_active_tasks(conn: Connection) -> list[ActiveTask]:
    """Return every active task of an active pipeline, by pipeline and task code."""
    return [ActiveTask(**r._mapping) for r in conn.execute(statement(conn, "active_tasks"))]


def fetch_commit_positions(conn: Connection) -> dict[int, str | None]:
    """Return each active pipeline's ``COMMIT_POSITIONS`` by pipeline id, read live."""
    rows = conn.execute(statement(conn, "pipeline_commit_positions"))
    return {int(r.pipeline_id): r.commit_positions for r in rows}


def fetch_pipeline_parameters(conn: Connection) -> list[tuple[str, object]]:
    """Return every active pipeline's code and ``PIPELINE_PARAMETERS`` as stored."""
    rows = conn.execute(statement(conn, "active_pipeline_parameters"))
    return [(r.pipeline_code, r.pipeline_parameters) for r in rows]


@dataclass(frozen=True)
class DependencyEdge:
    """An active dependency of an active task, with what is known of its upstream task.

    ``written_pipeline_id`` is the row's ``DEPENDS_ON_PIPELINE_ID``; ``depends_on_pipeline_id``
    is the pipeline the upstream task belongs to.
    """

    pipeline_code: str
    task_code: str
    run_condition: str
    written_pipeline_id: int | None
    depends_on_task_id: int
    depends_on_task_code: str
    depends_on_handler: str
    depends_on_task_active: bool
    depends_on_pipeline_id: int
    depends_on_pipeline_code: str
    depends_on_pipeline_active: bool

    @property
    def label(self) -> str:
        """The dependent task, ``PIPELINE_CODE.TASK_CODE``."""
        return f"{self.pipeline_code}.{self.task_code}"

    @property
    def depends_on_label(self) -> str:
        """The upstream task, ``PIPELINE_CODE.TASK_CODE``."""
        return f"{self.depends_on_pipeline_code}.{self.depends_on_task_code}"

    @property
    def kind(self) -> str:
        """What the condition reads of the upstream: one flag's kind, else ``CONDITION``."""
        condition = parse(self.run_condition, Scope.TASK)
        full = (*self.depends_on_pipeline_code.split("."), self.depends_on_task_code)
        same = self.depends_on_pipeline_code == self.pipeline_code
        for ref in condition.refs:
            if full[-len(ref.parts) :] == ref.parts and (len(ref.parts) > 1 or same):
                return edge_kind(condition, ref.parts)
        return EdgeKind.CONDITION


def always_before(edges: list[DependencyEdge]) -> dict[str, list[int]]:
    """Map each task label to the ids of its pipeline's tasks that always succeed before it.

    Only plain ``.SUCCESS`` conditions on a task of the same pipeline chain; any other
    condition may run the task without the upstream. ``validate`` reports bad conditions.
    """
    direct: dict[str, list[tuple[int, str]]] = {}
    for edge in edges:
        try:
            success = edge.kind == EdgeKind.SUCCESS
        except ConditionError:
            success = False
        same = edge.depends_on_pipeline_code == edge.pipeline_code
        if success and same and edge.depends_on_task_active:
            direct.setdefault(edge.label, []).append(
                (edge.depends_on_task_id, edge.depends_on_label)
            )
    found: dict[str, list[int]] = {}
    for label in direct:
        seen: set[int] = set()
        pending = [label]
        while pending:
            for task_id, upstream in direct.get(pending.pop(), []):
                if task_id not in seen:
                    seen.add(task_id)
                    pending.append(upstream)
        found[label] = sorted(seen)
    return found


def fetch_task_dependency_edges(conn: Connection) -> list[DependencyEdge]:
    """Return every active dependency of an active task of an active pipeline."""
    return [
        DependencyEdge(**r._mapping)
        for r in conn.execute(
            statement(conn, "active_task_dependency_edges").columns(
                depends_on_task_active=Boolean, depends_on_pipeline_active=Boolean
            )
        )
    ]


@dataclass(frozen=True)
class PipelineEdge:
    """An active dependency of an active pipeline on another."""

    pipeline_code: str
    depends_on_pipeline_code: str
    start_condition: str | None
    qualified_name: str
    depends_on_pipeline_active: bool

    @property
    def kind(self) -> str:
        """Classify this edge using its source pipeline's start condition."""
        return pipeline_edge_kind(
            self.start_condition, self.depends_on_pipeline_code, self.qualified_name
        )


def fetch_pipeline_edges(conn: Connection, *, project_only: bool = False) -> list[PipelineEdge]:
    """Return every active dependency of an active pipeline, upstream active or not."""
    return [
        PipelineEdge(**r._mapping)
        for r in conn.execute(
            statement(
                conn,
                "catalog_pipeline_edges" if project_only else "active_pipeline_dependency_edges",
            ).columns(depends_on_pipeline_active=Boolean)
        )
    ]
