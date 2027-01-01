"""Convert the Python values a script lands, by the declared type of their column."""

from __future__ import annotations

import json
import math
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID

from etl_craft.core.errors import HandlerError
from etl_craft.core.load_rules import ColumnKind, ColumnTypeInfo
from etl_craft.core.time import as_utc
from etl_craft.warehouse.screening import (
    FLAG_DATE,
    FLAG_DATETIME,
    FLAG_FRACTIONAL_INT,
    FLAG_NONE,
)

_NUMBER_KINDS = frozenset({ColumnKind.INTEGER, ColumnKind.DECIMAL, ColumnKind.FLOAT})


def _bad_python_type(
    label: str, index: int, col_name: str, value: object, expected: str
) -> HandlerError:
    return HandlerError(
        f"{label}: row {index}, column {col_name}: unsupported Python type "
        f"{type(value).__name__}; expected {expected}; convert the value before replace_landing"
    )


def unwrap_numpy(value: object) -> object:
    """Convert 0-d NumPy scalars via ``.item()`` without importing ``numpy``."""
    if type(value).__module__.split(".", 1)[0] == "numpy" and getattr(value, "ndim", None) == 0:
        item = getattr(value, "item", None)
        if callable(item):
            return item()
    return value


def round_half_away_from_zero(dec: Decimal) -> int:
    """Round a finite fractional Decimal half away from zero with no context-precision limit."""
    sign, digits, exp = dec.as_tuple()
    if not isinstance(exp, int) or exp >= 0:
        return int(dec)
    num = int("".join(str(d) for d in digits))
    scale: int = int(10 ** (-exp))
    quot, rem = divmod(num, scale)
    rounded = quot + (1 if rem * 2 >= scale else 0)
    return -rounded if sign else rounded


def _encode_temporal(value: date, info: ColumnTypeInfo) -> tuple[str, str]:
    is_temporal_col = info.kind in {ColumnKind.DATE, ColumnKind.TIMESTAMP}
    if isinstance(value, datetime):
        flag = FLAG_DATETIME if is_temporal_col else FLAG_NONE
        if value.tzinfo is not None:
            utc = as_utc(value)
            if info.kind == ColumnKind.TIMESTAMP and not info.with_tz:
                return utc.replace(tzinfo=None).isoformat(sep=" "), flag
            return utc.isoformat(sep=" "), flag
        return value.isoformat(sep=" "), flag
    return value.isoformat(), (FLAG_DATE if is_temporal_col else FLAG_NONE)


def _encode_number(value: int | float | Decimal, info: ColumnTypeInfo) -> tuple[str, str]:
    if isinstance(value, int):
        return str(value), FLAG_NONE
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN", FLAG_NONE
        if math.isinf(value):
            return ("-Infinity" if value < 0 else "Infinity"), FLAG_NONE
        dec = Decimal(str(value))
    else:
        if value.is_nan():
            return "NaN", FLAG_NONE
        if value.is_infinite():
            return ("-Infinity" if value.is_signed() else "Infinity"), FLAG_NONE
        dec = value
    if dec == dec.to_integral_value():
        return format(dec.to_integral_value(), "f"), FLAG_NONE
    flag = FLAG_NONE
    if info.kind == ColumnKind.INTEGER and info.min_int is not None and info.max_int is not None:
        rounded = round_half_away_from_zero(dec)
        if info.min_int <= rounded <= info.max_int:
            flag = FLAG_FRACTIONAL_INT
    return format(dec, "f"), flag


def _encode_bool(
    value: bool, info: ColumnTypeInfo, label: str, index: int, col_name: str
) -> tuple[str, str]:
    if info.kind in _NUMBER_KINDS:
        return ("1" if value else "0"), FLAG_NONE
    if info.kind in {ColumnKind.BOOLEAN, ColumnKind.TEXT}:
        return ("true" if value else "false"), FLAG_NONE
    raise _bad_python_type(label, index, col_name, value, f"a value compatible with {info.raw}")


def _encode_json_scalar(val: object, label: str, index: int, col_name: str) -> str:
    """Serialize one non-container Python value to strict JSON."""
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            raise _bad_python_type(label, index, col_name, val, "a finite JSON number")
        return json.dumps(val, allow_nan=False)
    if isinstance(val, Decimal):
        if not val.is_finite():
            raise _bad_python_type(label, index, col_name, val, "a finite JSON number")
        return format(val, "f")
    if isinstance(val, str):
        return json.dumps(val)
    if isinstance(val, datetime):
        return json.dumps(as_utc(val).isoformat() if val.tzinfo is not None else val.isoformat())
    if isinstance(val, (date, time)):
        return json.dumps(val.isoformat())
    if isinstance(val, UUID):
        return json.dumps(str(val))
    raise _bad_python_type(label, index, col_name, val, "a JSON-serializable value")


def _encode_json(value: object, label: str, index: int, col_name: str) -> str:
    """Serialize a Python value to strict JSON: ISO dates/times, UUID text, exact Decimal."""
    val = unwrap_numpy(value)
    if isinstance(val, (list, tuple)):
        return "[" + ",".join(_encode_json(item, label, index, col_name) for item in val) + "]"
    if isinstance(val, dict):
        parts: list[str] = []
        for k, v in val.items():
            if not isinstance(k, str):
                raise _bad_python_type(label, index, col_name, k, "a string JSON object key")
            parts.append(f"{json.dumps(k)}:{_encode_json(v, label, index, col_name)}")
        return "{" + ",".join(parts) + "}"
    return _encode_json_scalar(val, label, index, col_name)


def _encode_complex(
    value: object, info: ColumnTypeInfo, label: str, index: int, col_name: str
) -> tuple[object, str]:
    upper = info.raw.strip().upper()
    if upper.endswith("[]") or upper.startswith("ARRAY"):
        if isinstance(value, (list, tuple)):
            return [unwrap_numpy(item) for item in value], FLAG_NONE
        raise _bad_python_type(label, index, col_name, value, f"a list or tuple for {info.raw}")
    if isinstance(value, dict):
        return {k: unwrap_numpy(v) for k, v in value.items()}, FLAG_NONE
    raise _bad_python_type(label, index, col_name, value, f"a dict for {info.raw}")


def _encode_scalar(
    val: object, info: ColumnTypeInfo, label: str, index: int, col_name: str
) -> tuple[object, str]:
    if isinstance(val, str):
        return val, FLAG_NONE
    if isinstance(val, (int, float, Decimal)):
        return _encode_number(val, info)
    if isinstance(val, date):
        return _encode_temporal(val, info)
    if isinstance(val, time):
        return val.isoformat(), FLAG_NONE
    if isinstance(val, timedelta):
        return f"{val.days} days {val.seconds}.{val.microseconds:06d} seconds", FLAG_NONE
    if isinstance(val, UUID):
        return str(val), FLAG_NONE
    raise _bad_python_type(label, index, col_name, val, f"a supported value for {info.raw}")


def encode_value(
    value: object, info: ColumnTypeInfo, label: str, index: int, col_name: str
) -> tuple[object, str]:
    """Convert one Python value to its staged form plus single-char flag, no str() fallback."""
    val = unwrap_numpy(value)
    if val is None:
        return None, FLAG_NONE
    if info.kind == ColumnKind.BINARY:
        if isinstance(val, (bytes, bytearray, memoryview)):
            return bytes(val), FLAG_NONE
        raise _bad_python_type(label, index, col_name, val, "bytes, bytearray, or memoryview")
    if info.kind == ColumnKind.COMPLEX:
        return _encode_complex(val, info, label, index, col_name)
    if isinstance(val, (bytes, bytearray, memoryview)):
        raise _bad_python_type(label, index, col_name, val, f"non-binary value for {info.raw}")
    if isinstance(val, bool):
        return _encode_bool(val, info, label, index, col_name)
    if isinstance(val, (dict, list, tuple)):
        if info.kind == ColumnKind.JSON:
            return _encode_json(val, label, index, col_name), FLAG_NONE
        raise _bad_python_type(label, index, col_name, val, f"a scalar value for {info.raw}")
    return _encode_scalar(val, info, label, index, col_name)


def typed_value(
    value: object, info: ColumnTypeInfo, label: str, index: int, col_name: str
) -> object:
    """Convert one Python value to bind to a column of its own type, as a CAST would read it.

    Text stays text, for the database to read.
    """
    encoded, flag = encode_value(value, info, label, index, col_name)
    val = unwrap_numpy(value)
    if encoded is None or isinstance(val, str):
        return encoded
    if info.kind == ColumnKind.BOOLEAN and isinstance(val, bool):
        return val
    if info.kind in _NUMBER_KINDS and isinstance(val, (int, float, Decimal)):
        return _typed_number(str(encoded), flag, info)
    if info.kind in {ColumnKind.DATE, ColumnKind.TIMESTAMP} and isinstance(val, date):
        return _typed_temporal(val, info)
    return encoded


def _typed_number(encoded: str, flag: str, info: ColumnTypeInfo) -> object:
    number = Decimal(encoded)
    if not number.is_finite():
        return float(encoded) if info.kind == ColumnKind.FLOAT else encoded
    if flag == FLAG_FRACTIONAL_INT:
        return round_half_away_from_zero(number)
    if info.kind == ColumnKind.FLOAT:
        return float(number)
    return int(number) if number == number.to_integral_value() else number


def _typed_temporal(value: date, info: ColumnTypeInfo) -> date:
    if not isinstance(value, datetime):
        return value if info.kind == ColumnKind.DATE else datetime.combine(value, time())
    moment = as_utc(value) if value.tzinfo is not None or info.with_tz else value
    if info.kind == ColumnKind.DATE:
        return moment.date()
    return moment if info.with_tz else moment.replace(tzinfo=None)
