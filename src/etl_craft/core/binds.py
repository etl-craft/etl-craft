"""Bounded bind lists, so a data-dependent ``IN`` list never reaches a database's bind limit."""

from collections.abc import Iterator, Sequence
from typing import TypeVar

BIND_BATCH = 400
"""Values bound per statement; well under SQLite's smallest limit of 999 bound parameters."""

T = TypeVar("T")


def bind_batches(values: Sequence[T]) -> Iterator[list[T]]:
    """Yield ``values`` in order, ``BIND_BATCH`` at a time; nothing for an empty sequence."""
    for start in range(0, len(values), BIND_BATCH):
        yield list(values[start : start + BIND_BATCH])
