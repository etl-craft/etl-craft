"""Destination-native casts for declared reference values."""

from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DataError, DBAPIError

from etl_craft.core.enums import FailureClass
from etl_craft.core.failures import Failure
from etl_craft.dialects.failure_evidence import driver_error


def is_cast_value_failure(error: BaseException, failure: Failure) -> bool:
    """Separate data exceptions from permanent authentication and statement failures."""
    if failure.kind != FailureClass.PERMANENT:
        return False
    if isinstance(error, DBAPIError) and error.connection_invalidated:
        return False
    if failure.code is not None and len(failure.code) == 5:
        return failure.code.startswith("22")
    return isinstance(error, DataError) or getattr(driver_error(error), "error_name", None) in {
        "INVALID_CAST_ARGUMENT",
        "NUMERIC_VALUE_OUT_OF_RANGE",
    }


def cast_value(conn: Connection, kind: str, value: object) -> object:
    """Cast using a type already parsed as a warehouse DataType."""
    if value is None:
        return conn.execute(text(f"SELECT CAST(NULL AS {kind})")).scalar_one()
    return conn.execute(text(f"SELECT CAST(:value AS {kind})"), {"value": value}).scalar_one()
