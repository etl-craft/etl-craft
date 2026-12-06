"""Bounded, parameterized inserts shared by full mirrors, immutable archives and landing."""

from collections.abc import Iterable, Iterator

from sqlalchemy import TextClause, text

STATEMENT_BYTES = 256 * 1024
"""Estimated bytes of values in one statement, under every warehouse's statement-size limit."""


def value_bytes(values: tuple[object, ...]) -> int:
    """Estimate a row's bound size: four bytes a character, 64 for any other value."""
    return sum(
        len(v) * 4 if isinstance(v, str) else len(v) if isinstance(v, bytes) else 64 for v in values
    )


def statements(
    rows: Iterable[tuple[object, ...]], width: int, bound_values: int
) -> Iterator[list[tuple[object, ...]]]:
    """Group rows into statements within the dialect's bound values and STATEMENT_BYTES."""
    per_statement = max(1, bound_values // max(1, width))
    chunk: list[tuple[object, ...]] = []
    used = 0
    for row in rows:
        size = value_bytes(row)
        if chunk and (used + size > STATEMENT_BYTES or len(chunk) >= per_statement):
            yield chunk
            chunk, used = [], 0
        chunk.append(row)
        used += size
    if chunk:
        yield chunk


def insert_rows(
    table: str,
    names: list[str],
    rows: list[tuple[object, ...]],
) -> tuple[TextClause, dict[str, object]]:
    """Bind every cell while keeping SQL identifiers separate from data."""
    groups = ", ".join(
        "(" + ", ".join(f":r{r}c{c}" for c in range(len(names))) + ")" for r in range(len(rows))
    )
    params = {f"r{r}c{c}": value for r, row in enumerate(rows) for c, value in enumerate(row)}
    return text(f"INSERT INTO {table} ({', '.join(names)}) VALUES {groups}"), params
