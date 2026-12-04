"""Mapping operators rendered from the lineage parser's existing SQL tree."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlglot import exp

from etl_craft.core.enums_lineage import MappingKind
from etl_craft.handlers.mapping_logic import MappingLogic, grouping, predicates

if TYPE_CHECKING:
    from etl_craft.handlers.lineage import Edge


@dataclass(frozen=True)
class MappingStep:
    """One operator of the SELECT's execution flow and its warehouse-dialect expression.

    ``id`` names the step and ``inputs`` the steps whose rows it reads, so the steps form the
    query's flow: a table, the filters on that table alone, each join of two inputs, the filters
    across tables, the aggregate, and set operations over their branches. ``name`` is a source's
    alias, or for a join the alias of the relation it brings in.
    """

    kind: MappingKind
    expression: str
    name: str = ""
    logic: tuple[MappingLogic, ...] = ()
    id: str = ""
    inputs: tuple[str, ...] = ()


def render(node: exp.Expr, dialect: str | None) -> str:
    """Hide only the trace's synthetic default namespace when rendering its SQL."""
    display = node.copy()
    for table in display.find_all(exp.Table):
        if table.catalog == "__etl_craft":
            table.set("catalog", None)
        if table.db == "__unqualified":
            table.set("db", None)
    return display.sql(dialect=dialect)


def steps(tree: exp.Query, dialect: str | None) -> tuple[MappingStep, ...]:
    """Build the SELECT's execution flow from its tree, in the order its rows move."""
    flow = _Flow(dialect)
    flow.query(tree)
    return tuple(flow.steps)


class _Flow:
    def __init__(self, dialect: str | None) -> None:
        self.dialect = dialect
        self.steps: list[MappingStep] = []
        self.ctes: dict[str, tuple[str, exp.Expr]] = {}

    def add(
        self,
        kind: MappingKind,
        expression: str,
        inputs: tuple[str, ...],
        name: str = "",
        logic: tuple[MappingLogic, ...] = (),
    ) -> str:
        step = MappingStep(kind, expression, name, logic, f"{kind}:{len(self.steps)}", inputs)
        self.steps.append(step)
        return step.id

    def query(self, node: exp.Expr) -> str:
        """Add one query's steps; return the step that yields its rows."""
        with_ = node.args.get("with_") or node.args.get("with")
        for cte in with_.expressions if with_ is not None else ():
            self.ctes[cte.alias] = (self.query(cte.this), cte.this)
        if isinstance(node, exp.Subquery):
            return self.query(node.this)
        if isinstance(node, exp.SetOperation):
            left, right = self.query(node.left), self.query(node.right)
            keyword = type(node).__name__.upper() + ("" if node.args.get("distinct") else " ALL")
            return self.add(MappingKind.SET, keyword, (left, right))
        if isinstance(node, exp.Select):
            return self.select(node)
        return self.add(MappingKind.SOURCE, render(node, self.dialect), ())

    def relation(self, node: exp.Expr) -> tuple[str, str]:
        """Return the step yielding a FROM or JOIN relation's rows, and its alias."""
        alias = node.alias_or_name
        if isinstance(node, exp.Table) and not node.db and node.name in self.ctes:
            flow, body = self.ctes[node.name]
        elif isinstance(node, exp.Table):
            return self.add(MappingKind.SOURCE, render(node, self.dialect), (), name=alias), alias
        else:
            body = node.this if isinstance(node, exp.Subquery) else node
            flow = self.query(body)
        # A derived relation is a named box fed by its own flow, holding its original query.
        return self.add(MappingKind.SOURCE, render(body, self.dialect), (flow,), name=alias), alias

    def select(self, select: exp.Select) -> str:
        source = select.args.get("from_") or select.args.get("from")
        if source is None:
            return self.add(MappingKind.SOURCE, render(select, self.dialect), ())
        first, first_alias = self.relation(source.this)
        joins = select.args.get("joins") or []
        related = [(join, *self.relation(join.this)) for join in joins]
        current = {first_alias: first, **{alias: step for _, step, alias in related}}
        # A table's own filter runs before its joins unless an outer join keeps its unmatched rows.
        outer = {first_alias} if any(join.side not in ("", "LEFT") for join in joins) else set()
        outer |= {alias for join, _, alias in related if join.side}
        where = select.args.get("where")
        later: list[exp.Expr] = []
        own: dict[str, list[exp.Expr]] = {}
        for condition in _conjuncts(where.this if where is not None else None):
            owners = {column.table for column in condition.find_all(exp.Column)} - {""}
            if len(current) == 1:
                owners = {first_alias}
            owner = next(iter(owners)) if len(owners) == 1 else None
            if owner in current and owner not in outer:
                own.setdefault(owner, []).append(condition)
            else:
                later.append(condition)
        for owner, conditions in own.items():
            current[owner] = self.filter(conditions, current[owner])
        step = current[first_alias]
        for join, _, alias in related:
            step = self.add(
                MappingKind.JOIN,
                render(join, self.dialect),
                (step, current[alias]),
                name=alias,
                logic=predicates(join.args.get("on"), self.dialect, join=True),
            )
        if later:
            step = self.filter(later, step)
        group = select.args.get("group")
        if group is not None:
            step = self.add(
                MappingKind.AGGREGATE,
                render(group, self.dialect),
                (step,),
                logic=grouping(group, select, self.dialect),
            )
        elif any(item.find(exp.AggFunc) for item in select.expressions):
            step = self.add(
                MappingKind.AGGREGATE,
                "",
                (step,),
                logic=grouping(exp.Group(), select, self.dialect),
            )
        return step

    def filter(self, conditions: list[exp.Expr], step: str) -> str:
        condition = exp.and_(*conditions, copy=False) if len(conditions) > 1 else conditions[0]
        return self.add(
            MappingKind.FILTER,
            render(exp.Where(this=condition), self.dialect),
            (step,),
            logic=tuple(row for item in conditions for row in predicates(item, self.dialect)),
        )


def _conjuncts(node: exp.Expr | None) -> list[exp.Expr]:
    if node is None:
        return []
    if isinstance(node, exp.Paren) and isinstance(node.this, exp.And):
        return _conjuncts(node.this)
    if isinstance(node, exp.And):
        return [*_conjuncts(node.left), *_conjuncts(node.right)]
    return [node]


def parse_select(sql: str, dialect: str | None) -> exp.Query:
    """Read one managed SELECT for column tracing and relational mapping."""
    import sqlglot
    from sqlglot.errors import SqlglotError

    from etl_craft.core.errors import MetadataError

    try:
        tree = sqlglot.parse_one(sql, read=dialect)
    except SqlglotError as error:
        raise MetadataError(f"the SELECT could not be parsed: {error}; correct its SQL") from error
    if not isinstance(tree, exp.Query):
        raise MetadataError(
            "the statement is not a SELECT; expected a SELECT query; "
            "correct SELECT_QUERY or the SQL file"
        )
    return tree


@dataclass(frozen=True)
class TraceContext:
    """The target and warehouse contract for one parsed SELECT."""

    target: str
    dialect: str | None
    catalog: str | None = None
    schemas: Mapping[str, Mapping[str, str]] | None = None
    cached_edges: tuple[Edge, ...] = ()


@dataclass(frozen=True)
class SelectTrace:
    """One qualified tree and the column edges traced from that same object."""

    tree: exp.Query
    edges: list[Edge]
