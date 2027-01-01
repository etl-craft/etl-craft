"""Fingerprint database values in Python, for a warehouse whose SQL has no common hash function."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from hashlib import md5
from uuid import UUID

from etl_craft.core.errors import SqlGuardError
from etl_craft.core.time import as_utc


def value_hash(values: Iterable[object]) -> str:
    """Hash values as their column returns them: typed, NULL-tagged and length-prefixed."""
    parts = []
    for value in values:
        if value is None:
            parts.append("N")
            continue
        kind, text = _canonical(value)
        parts.append(f"{kind}{len(text)}:{text}")
    return md5("".join(parts).encode(), usedforsecurity=False).hexdigest()


def _canonical(value: object) -> tuple[str, str]:
    """Return a value's kind and text, the same for every Python type a driver may return."""
    if isinstance(value, str):
        return "s", value
    if isinstance(value, (bool, int, float, Decimal)):
        return "n", _number(value)
    if isinstance(value, datetime):
        moment = as_utc(value).replace(tzinfo=None) if value.tzinfo is not None else value
        return "t", moment.isoformat(timespec="microseconds")
    if isinstance(value, (date, time)):
        return "d", value.isoformat()
    if isinstance(value, timedelta):
        return "i", str(value // timedelta(microseconds=1))
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "b", bytes(value).hex()
    if isinstance(value, UUID):
        return "s", str(value)
    raise SqlGuardError(
        f"a value of Python type {type(value).__name__} cannot be fingerprinted; expected text, a "
        "number, a date, a time or bytes; cast the column to one of them in the SELECT and in "
        "columns.csv"
    )


def _number(value: bool | int | float | Decimal) -> str:
    number = Decimal(repr(value)) if isinstance(value, float) else Decimal(value)
    if not number.is_finite():
        return str(number)
    text = format(number, "f")
    text = text.rstrip("0").rstrip(".") if "." in text else text
    return "0" if text in {"-0", ""} else text
