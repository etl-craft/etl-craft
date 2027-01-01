"""Row fingerprints on a generic warehouse, computed from the values its driver returns."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from etl_craft.core.errors import SqlGuardError
from etl_craft.core.value_hashes import value_hash

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ([None], [""]),
        ([None], ["N"]),
        (["1"], [1]),
        (["a", "bc"], ["ab", "c"]),
        (["a", None], [None, "a"]),
        (["a"], ["a "]),
        ([date(2026, 1, 1)], [datetime(2026, 1, 1)]),
        ([0.1], [0.2]),
        ([b"a"], ["a"]),
    ],
)
def test_different_values_have_different_hashes(left: list[object], right: list[object]) -> None:
    """Types, NULL and the borders between values all count."""
    assert value_hash(left) != value_hash(right)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (Decimal("10.50"), Decimal("10.5")),
        (10, Decimal("10.00")),
        (
            datetime(2026, 1, 31, 10, tzinfo=UTC),
            datetime(2026, 1, 31, 10),
        ),
    ],
)
def test_one_value_has_one_hash_however_a_driver_returns_it(left: object, right: object) -> None:
    """A scale or a UTC marker says nothing about the stored value."""
    assert value_hash([left]) == value_hash([right])


def test_a_value_it_cannot_read_exactly_is_refused() -> None:
    """A guess would make every later check of the row wrong."""
    with pytest.raises(SqlGuardError, match="dict"):
        value_hash([{"a": 1}])
