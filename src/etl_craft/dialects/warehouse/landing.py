"""Dialect-owned single-publication replacement of an owned landing batch."""

from collections.abc import Mapping
from datetime import UTC, datetime

from sqlalchemy import TextClause, text
from sqlalchemy.engine import Connection

from etl_craft.core.errors import HandlerError
from etl_craft.core.landing import GENERATED_COLUMNS, LandingWrite
from etl_craft.core.text import is_safe_identifier, is_safe_object_ref
from etl_craft.dialects.warehouse.base import WarehouseDialect
from etl_craft.dialects.warehouse.metadata import declared_type
from etl_craft.dialects.warehouse.row_ids import row_number

TAGS = {"ec_landing_task_id": "BIGINT", "ec_item_key": "VARCHAR(512)"}
RESERVED = GENERATED_COLUMNS


def columns(dialect: WarehouseDialect, write: LandingWrite) -> dict[str, str]:
    """Validate identifiers and declared type syntax independently of row values."""
    if not is_safe_object_ref(write.contract.target):
        raise HandlerError("replace_landing target must be schema.table; correct the declaration")
    result = {}
    for name, kind in write.contract.columns:
        if not is_safe_identifier(name) or name.lower() in RESERVED:
            raise HandlerError(
                f"replace_landing column {name!r}; expected plain "
                "business identifier; remedy: correct CFG_COLUMNS"
            )
        stored = declared_type(dialect, kind)
        if stored is None:
            raise HandlerError(
                f"column {name}: invalid declared type {kind!r}; remedy: correct CFG_COLUMNS"
            )
        result[name] = stored
    return result


def raw_stage_columns(
    dialect: WarehouseDialect,
    kinds: Mapping[str, str],
    *,
    native_columns: frozenset[str] = frozenset(),
    has_flags: bool = False,
) -> dict[str, str]:
    """Stage business columns as text (native type for binary/complex) + optional etl_flags text."""
    result: dict[str, str] = {
        name: (kind if name.lower() in native_columns else dialect.string_type)
        for name, kind in kinds.items()
    }
    if has_flags:
        result["etl_flags"] = dialect.string_type
    return result


def stage_insert(
    stage: str, kinds: Mapping[str, str], rows: list[tuple[object, ...]]
) -> tuple[TextClause, dict[str, object]]:
    """Bound all incoming values and cast against the declared contract."""
    groups = ", ".join(
        "(" + ", ".join(f"CAST(:r{r}c{c} AS {kind})" for c, kind in enumerate(kinds.values())) + ")"
        for r in range(len(rows))
    )
    values = {f"r{r}c{c}": value for r, row in enumerate(rows) for c, value in enumerate(row)}
    return text(f"INSERT INTO {stage} ({', '.join(kinds)}) VALUES {groups}"), values


def publish_statements(
    conn: Connection,
    dialect: WarehouseDialect,
    write: LandingWrite,
    stage: str,
    shapes: tuple[Mapping[str, str], Mapping[str, str]],
    base: int,
) -> tuple[tuple[str, ...], dict[str, object]]:
    """Delete owned old rows and insert new rows with one atomic target MERGE."""
    kinds, actual = shapes
    target = dialect.relation(write.contract.target)
    parameters: dict[str, object] = {
        "landing_owner": write.contract.task_id,
        "landing_item": write.item_key,
        "pipeline_id": write.pipeline_id,
        "pipeline_run_id": write.pipeline_run_id,
        "task_run_id": write.task_run_id,
    }
    scope = "ec_landing_task_id=:landing_owner"
    if write.item_key is not None:
        scope += " AND ec_item_key=:landing_item"
    inserts = dict(kinds)
    inserts.update(
        ec_pipeline_id="BIGINT", ec_pipeline_run_id="BIGINT", ec_task_run_id="BIGINT", **TAGS
    )
    expressions = {name: "n." + name for name in kinds}
    expressions.update(
        ec_pipeline_id=":pipeline_id",
        ec_pipeline_run_id=":pipeline_run_id",
        ec_task_run_id=":task_run_id",
        ec_landing_task_id=":landing_owner",
        ec_item_key=":landing_item",
    )
    for stamp in ("ec_created_at", "ec_updated_at"):
        if stamp in actual:
            inserts[stamp] = actual[stamp]
            expressions[stamp] = ":now" if dialect.standard_sql else "CURRENT_TIMESTAMP"
    inserts["ec_row_id"] = "BIGINT"
    if dialect.standard_sql:
        # Plain UTC and a literal base: the standard has no untyped bind value in a sum.
        parameters["now"] = datetime.now(UTC).replace(tzinfo=None)
        expressions["ec_row_id"] = f"{int(base)} + ROW_NUMBER() OVER ()"
    else:
        parameters["landing_base"] = int(base)
        expressions["ec_row_id"] = row_number(":landing_base")
    deleting = ", ".join(f"CAST(NULL AS {kind}) AS {name}" for name, kind in inserts.items())
    creating = ", ".join(f"{expressions[name]} AS {name}" for name in inserts)
    names = ", ".join(inserts)
    if not dialect.supports_insert_merge(conn):
        return (
            f"DELETE FROM {target} WHERE {scope}",
            f"INSERT INTO {target} ({names}) SELECT {creating} FROM {stage} n",
        ), parameters
    source = (
        f"(SELECT ec_row_id AS landing_match, {deleting} FROM {target} WHERE {scope} "
        f"UNION ALL SELECT CAST(NULL AS BIGINT) AS landing_match, {creating} FROM {stage} n)"
    )
    names = ", ".join(inserts)
    values = ", ".join("s." + name for name in inserts)
    sql = (
        f"MERGE INTO {target} t USING {source} s ON t.ec_row_id=s.landing_match "
        f"WHEN MATCHED THEN DELETE WHEN NOT MATCHED THEN INSERT ({names}) VALUES ({values})"
    )
    return (sql,), parameters
