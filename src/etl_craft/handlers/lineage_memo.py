"""SQL parse facts and traced lineage remembered within one process by their complete inputs.

A long-running controller rebuilds the catalog from mostly unchanged SELECTs; each result here is
a pure function of its arguments, so an unchanged task is neither parsed nor traced again.
"""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

from sqlglot import exp

from etl_craft.dialects.query_analysis import PARSE_MEMO
from etl_craft.handlers.lineage_mapping import MappingStep, TraceContext, parse_select, steps

if TYPE_CHECKING:
    from etl_craft.handlers.lineage import Edge

Schemas = tuple[tuple[str, tuple[tuple[str, str], ...]], ...]
"""Source schemas as a hashable value: each table with its columns and types, in column order."""


def frozen(schemas: dict[str, dict[str, str]]) -> Schemas:
    """Return ``schemas`` as a hashable value; column order stays, since ``*`` expands by it."""
    return tuple(sorted((table, tuple(columns.items())) for table, columns in schemas.items()))


@lru_cache(maxsize=PARSE_MEMO)
def parse_facts(
    select_sql: str, dialect: str | None, catalog: str | None
) -> tuple[tuple[str, ...], frozenset[str]]:
    """Return the tables a SELECT reads and the column names it uses."""
    from etl_craft.handlers.lineage import referenced_tables

    tree = parse_select(select_sql, dialect)
    named = frozenset(column.name.lower() for column in tree.find_all(exp.Column))
    return referenced_tables(tree, dialect=dialect, catalog=catalog), named


@lru_cache(maxsize=PARSE_MEMO)
def traced(
    select_sql: str,
    target: str,
    dialect: str | None,
    catalog: str | None,
    schemas: Schemas,
) -> tuple[tuple[Edge, ...], tuple[MappingStep, ...]]:
    """Trace a SELECT's edges and return them with its relational mapping.

    The lineage cache stores edges under a key made of these same inputs, so a caller holding
    cached edges for them uses those and this mapping.
    """
    from etl_craft.handlers.lineage import trace

    context = TraceContext(target, dialect, catalog, {t: dict(c) for t, c in schemas}, ())
    result = trace(parse_select(select_sql, dialect), context)
    return tuple(result.edges), steps(result.tree, dialect)
