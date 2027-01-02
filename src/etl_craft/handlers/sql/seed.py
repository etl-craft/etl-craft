"""Reference row publication through the managed replacement implementation."""

from collections.abc import Iterable
from datetime import UTC, datetime

from sqlalchemy import text

from etl_craft.core.enums import SqlAction
from etl_craft.core.protection_state import RowProtection
from etl_craft.handlers.sql.creation import replace_select
from etl_craft.handlers.sql.protection import refuse_replacement
from etl_craft.handlers.sql.protection_columns import business_columns, typed_fingerprint
from etl_craft.handlers.sql.session import Session
from etl_craft.handlers.sql.tables import AUDIT_COLUMNS, check_column_names, declared_columns


def replace_seed(
    session: Session,
    columns: tuple[tuple[str, str], ...],
    rows: list[dict[str, object]],
    merge: tuple[SqlAction, tuple[str, ...]] | None,
    actor: str,
) -> None:
    """Prepare declared rows and the merge's audit shape, then publish atomically."""
    refuse_replacement(session)
    check_column_names(session, [name for name, _ in columns])
    stage = _declared_stage(session, "seed", columns)
    if rows:
        names = ", ".join(name for name, _ in columns)
        bindings = ", ".join(":" + name for name, _ in columns)
        session.conn.execute(
            text(f"INSERT INTO {stage} ({names}) VALUES ({bindings})"),
            rows,
        )
    action = SqlAction.CREATE_TABLE if merge is None else merge[0]
    managed = [
        (name, kind)
        for name, kind in declared_columns(session, columns, AUDIT_COLUMNS[action]).items()
        if name not in dict(columns)
    ]
    values = {
        "EC_CREATED_AT": ":now",
        "EC_UPDATED_AT": ":now",
        "EC_CREATED_BY": ":actor",
        "EC_UPDATED_BY": ":actor",
        "EC_ACTIVE_FLAG": "'Y'",
        "EC_DELETE_FLAG": "'N'",
    }
    session.bindings = {"now": datetime.now(UTC), "actor": actor}
    if merge:
        session.bindings["protection_baseline"] = RowProtection(None).encoded()
        values["EC_PROTECTION"] = ":protection_baseline"
        business = business_columns(tuple(name for name, _ in columns))
        types = {name.lower(): kind for name, kind in columns}
        values["EC_ROW_FINGERPRINT"] = typed_fingerprint(
            session.dialect,
            session.target,
            {c: types[c] for c in business},
            list(business),
            ":protection_baseline",
        )
        values["EC_ROW_HASH"] = session.dialect.hash_expression(
            list(merge[1]),
            [{column.lower(): kind for column, kind in columns}[name] for name in merge[1]],
        )
    projection = [name for name, _ in columns]
    projection.extend(f"CAST({values.get(name, 'NULL')} AS {kind})" for name, kind in managed)
    shaped = _declared_stage(session, "seed_shape", [*columns, *managed])
    names = ", ".join(name for name, _ in (*columns, *managed))
    session.run(
        f"INSERT INTO {shaped} ({names}) SELECT {', '.join(projection)} FROM {stage}",
        step="stage the seed audit values",
    )
    replace_select(session, f"SELECT * FROM {shaped}", len(rows))


def _declared_stage(session: Session, suffix: str, columns: Iterable[tuple[str, str]]) -> str:
    """Create an empty stage with declared types; Databricks drops the length of a CAST."""
    stage = session.scratch(suffix, persistent=True)
    declared = ", ".join(f"{name} {kind}" for name, kind in columns)
    session.run(
        session.dialect.declared_table_ddl(stage, declared, session.params),
        step=f"declare the {suffix} stage",
    )
    return stage
