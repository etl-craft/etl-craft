"""Keep erased people out of a generic warehouse's work tables, before anything else reads them.

The other warehouses filter the SELECT itself. Here a bare NULL gets its column's type only from
the work table, so the filter runs there instead.
"""

from __future__ import annotations

from collections.abc import Mapping

from etl_craft.core.enums_privacy import ErasureAction
from etl_craft.core.erasure import ErasureFilter
from etl_craft.core.errors import SqlGuardError
from etl_craft.dialects.warehouse.generic import GenericWarehouse
from etl_craft.handlers.sql.session import Session


def missing_column(target: str, erased: ErasureFilter) -> SqlGuardError:
    """Refuse a SELECT without a column that erasure must look at."""
    return SqlGuardError(
        f"{target}: erasure registers column {erased.column}, but the SELECT "
        "does not return it; correct the SELECT or lift the erasure entry"
    )


def drop_erased(session: Session, table: str, texts: Mapping[str, str] | None = None) -> None:
    """Remove the registered keys' rows from work table ``table``, or clear their values.

    ``texts`` names the column that holds each value's original text, where ``table`` has one.
    """
    if not session.erased:
        return
    names = {name.lower() for name, _ in session.columns(table)}
    for erased in session.erased:
        column = erased.column.lower()
        if column not in names:
            raise missing_column(session.target, erased)
        assert isinstance(session.dialect, GenericWarehouse)
        match = session.dialect.bound_match(session.conn, table, column, ":etl_erased")
        cleared = [column]
        if texts is not None:
            match = f"({match} OR {texts[column]} = :etl_erased)"
            cleared.append(texts[column])
        session.run_each(
            f"DELETE FROM {table} WHERE {match}"
            if erased.action == ErasureAction.DROP
            else f"UPDATE {table} SET {', '.join(f'{c} = NULL' for c in cleared)} WHERE {match}",
            [{"etl_erased": key} for key in erased.keys],
            step="leave out registered erasures",
        )
