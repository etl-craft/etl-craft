"""Stream rows to bounded scratch storage, apply load rules, and atomically publish landing."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import text
from sqlalchemy.engine import Connection, CursorResult
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.core.enums_load_rules import LoadAction, LoadProblem
from etl_craft.core.errors import HandlerError, SqlGuardError
from etl_craft.core.faults import fault_point
from etl_craft.core.landing import LandingResult, LandingWrite
from etl_craft.core.load_rules import (
    ColumnKind,
    ColumnTypeInfo,
    LoadRule,
    LoadRuleCount,
    classify_type,
    resolve_rule,
)
from etl_craft.core.text import sha256_hex
from etl_craft.dialects.warehouse.base import WarehouseDialect
from etl_craft.dialects.warehouse.copying import STATEMENT_BYTES, value_bytes
from etl_craft.dialects.warehouse.landing import (
    TAGS,
    columns,
    publish_statements,
    raw_stage_columns,
    stage_insert,
)
from etl_craft.dialects.warehouse.row_ids import (
    WRITER_SPAN,
    checked_base,
    next_id_sql,
    writer_floor,
)
from etl_craft.warehouse.landing_values import encode_value
from etl_craft.warehouse.screening import (
    RejectSaveRequest,
    RejectScope,
    ScreenShape,
    build_screening_sql,
    collect_counts,
    exceeded_limits,
    fail_error,
    over_limit,
    over_limit_error,
    save_rejects,
)
from etl_craft.warehouse.standard_insert import BATCH_VALUES
from etl_craft.warehouse.standard_landing import refuse_unsuitable, stage_rows

ROW_BYTES = 16 * 1024 * 1024
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _StreamSpec:
    """Single-pass Python encoding specification for one landing batch."""

    label: str
    names: tuple[str, ...]
    infos: tuple[ColumnTypeInfo, ...]
    flagged_indices: tuple[int, ...]
    has_flags: bool
    fail_max_lengths: tuple[int | None, ...]


def _stream_spec(
    label: str,
    names: tuple[str, ...],
    declared: Mapping[str, str],
    rules: tuple[LoadRule, ...],
) -> tuple[_StreamSpec, dict[str, int]]:
    infos = tuple(classify_type(declared[n.lower()]) for n in names)
    flag_positions: dict[str, int] = {}
    flagged_indices: list[int] = []
    pos = 1
    for idx, (name, info) in enumerate(zip(names, infos, strict=True)):
        if info.kind in {ColumnKind.DATE, ColumnKind.TIMESTAMP, ColumnKind.INTEGER}:
            flag_positions[name.lower()] = pos
            flagged_indices.append(idx)
            pos += 1
    fail_max_lengths = tuple(
        info.max_length
        if info.kind == ColumnKind.TEXT
        and info.max_length is not None
        and resolve_rule(rules, name, LoadProblem.TEXT_TOO_LONG).action == LoadAction.FAIL
        else None
        for name, info in zip(names, infos, strict=True)
    )
    return (
        _StreamSpec(
            label,
            names,
            infos,
            tuple(flagged_indices),
            bool(flag_positions),
            fail_max_lengths,
        ),
        flag_positions,
    )


def batches(
    rows: Iterable[Mapping[str, object]],
    names: tuple[str, ...],
    bound_values: int,
    spec: _StreamSpec | None = None,
    label: str = "replace_landing",
) -> Iterator[list[tuple[object, ...]]]:
    """Bound each batch by bind values and bytes while encoding rows in a single pass."""
    chunk: list[tuple[object, ...]] = []
    used = 0
    col_count = len(names) + (1 if spec is not None and spec.has_flags else 0)
    width = max(1, bound_values // max(1, col_count))
    name_set = set(names)
    err_prefix = spec.label if spec is not None else label
    for index, row in enumerate(rows, 1):
        if set(row) != name_set:
            raise HandlerError(
                f"{err_prefix} row {index}: columns {sorted(row)}; expected "
                f"{names}; remedy: supply exactly the declared business columns"
            )
        values: tuple[object, ...] = (
            tuple(row[name] for name in names) if spec is None else _encode_row(spec, row, index)
        )
        size = value_bytes(values)
        if size > ROW_BYTES:
            raise HandlerError(
                f"{err_prefix} row {index}: {size} bytes exceeds {ROW_BYTES}; "
                "remedy: reduce the individual source record"
            )
        if chunk and (used + size > STATEMENT_BYTES or len(chunk) >= width):
            yield chunk
            chunk, used = [], 0
        chunk.append(values)
        used += size
    if chunk:
        yield chunk


def _encode_row(spec: _StreamSpec, row: Mapping[str, object], index: int) -> tuple[object, ...]:
    encoded_vals: list[object] = []
    tags: list[str] = []
    for name, info, max_len in zip(spec.names, spec.infos, spec.fail_max_lengths, strict=True):
        val, tag = encode_value(row[name], info, spec.label, index, name)
        if max_len is not None and isinstance(val, str) and len(val) > max_len:
            raise SqlGuardError(
                f"{spec.label}: row {index}, column {name} "
                f"TEXT_TOO_LONG: length {len(val)} exceeds VARCHAR({max_len}) "
                f"(value: {val[:80]!r}). Fix the source or add a TEXT_TOO_LONG rule in "
                "config/load_rules.csv",
                load_rule_counts=(
                    LoadRuleCount(name, LoadProblem.TEXT_TOO_LONG, LoadAction.FAIL, 1),
                ),
            )
        encoded_vals.append(val)
        tags.append(tag)
    if spec.has_flags:
        encoded_vals.append("".join(tags[idx] for idx in spec.flagged_indices))
    return tuple(encoded_vals)


def _scratch_name(dialect: WarehouseDialect, target: str, base_bare: str, suffix: str) -> str:
    bare = f"{base_bare}_{suffix}"
    return bare if dialect.temporary_tables else target.rsplit(".", 1)[0] + "." + bare


def _create_empty_stage(
    conn: Connection, dialect: WarehouseDialect, stage: str, stage_cols: Mapping[str, str]
) -> str:
    body = (
        "SELECT "
        + ", ".join(f"CAST(NULL AS {kind}) AS {name}" for name, kind in stage_cols.items())
        + " WHERE 1=0"
    )
    actual_stage, ddl = dialect.scratch_ddl(stage, body)
    conn.execute(text(f"DROP TABLE IF EXISTS {actual_stage}"))
    conn.execute(text(ddl))
    return actual_stage


def _stamp(write: LandingWrite) -> dict[str, object]:
    return {
        "pipeline_run_id": write.pipeline_run_id,
        "pipeline_id": write.pipeline_id,
        "task_run_id": write.task_run_id,
        "now": datetime.now(UTC),
        "updated_by": write.updated_by,
    }


def _existing_reject_columns(conn: Connection, dialect: WarehouseDialect, target: str) -> set[str]:
    return {col[0].lower() for col in dialect.read_metadata(conn, f"{target}__rejects").columns}


def publish(
    conn: Connection,
    dialect: WarehouseDialect,
    write: LandingWrite,
    rows: Iterable[Mapping[str, object]],
) -> LandingResult:
    """Stream once, screen against load rules, save scoped rejects, and atomically publish."""
    kinds = columns(dialect, write)
    target = write.contract.target
    label = write.label or f"replace_landing {target}"
    if dialect.standard_sql:
        refuse_unsuitable(conn, dialect, write, label)
    actual = dialect.full_column_types(conn, target)
    if not actual:
        raise HandlerError(
            f"{label}: the target does not exist; expected a table with the columns columns.csv "
            "declares; remedy: add a SETUP_TABLE task for it that runs first"
        )
    if "ec_row_hash" in actual or "ec_protection" in actual:
        raise HandlerError(
            f"{label}: expected a non-SCD landing table; "
            "remedy: land first, then use a managed merge for protected targets"
        )
    for name, kind in TAGS.items():
        if name not in actual:
            conn.execute(text(dialect.add_column_sql(target, name, kind, target=True)))
    item = "none" if write.item_key is None else "item:" + write.item_key
    base_bare = (
        f"etl_landing_{write.contract.task_id}_" + sha256_hex(f"{target}:{item}".encode())[:24]
    )
    if dialect.standard_sql:
        return _publish_standard(conn, dialect, write, rows, (kinds, actual), (label, base_bare))
    declared_map = {n.lower(): t for n, t in write.contract.columns}
    names = tuple(kinds)
    spec, flag_positions = _stream_spec(label, names, declared_map, write.load_rules)
    native_cols = frozenset(
        name.lower()
        for name, info in zip(names, spec.infos, strict=True)
        if info.kind in {ColumnKind.BINARY, ColumnKind.COMPLEX}
    )
    stage_cols = raw_stage_columns(
        dialect, kinds, native_columns=native_cols, has_flags=spec.has_flags
    )
    stage_ref = _scratch_name(dialect, target, base_bare, "raw")
    stage = _create_empty_stage(conn, dialect, stage_ref, stage_cols)
    scratch_tables: list[str] = [stage]
    try:
        source_count = 0
        for chunk in batches(rows, names, dialect.bound_values, spec):
            conn.execute(*stage_insert(stage, stage_cols, chunk))
            source_count += len(chunk)
        conn.commit()
        if source_count == 0:
            if write.load_rules and _existing_reject_columns(conn, dialect, target):
                _save_landing_rejects(conn, dialect, write, stage, list(kinds), 0)
                conn.commit()
            empty_sel = (
                "(SELECT "
                + ", ".join(f"CAST(NULL AS {kind}) AS {name}" for name, kind in kinds.items())
                + " WHERE 1=0)"
            )
            _publish_source(conn, dialect, write, empty_sel, (kinds, actual), 0)
            return LandingResult(0, 0, (), bool(write.load_rules))
        kept_subquery, rejected, counts = _screen_landing(
            conn,
            dialect,
            write,
            stage,
            (kinds, actual, declared_map, native_cols, flag_positions),
            (source_count, base_bare, label, scratch_tables),
        )
        landed = source_count - rejected
        _publish_source(conn, dialect, write, kept_subquery, (kinds, actual), landed)
        return LandingResult(landed, rejected, counts, bool(write.load_rules))
    finally:
        _cleanup_scratch(conn, dialect, label, reversed(scratch_tables))


def _publish_standard(
    conn: Connection,
    dialect: WarehouseDialect,
    write: LandingWrite,
    rows: Iterable[Mapping[str, object]],
    shapes: tuple[Mapping[str, str], Mapping[str, str]],
    named: tuple[str, str],
) -> LandingResult:
    """Apply the load rules before the database sees a value, then publish the rows that fit."""
    label, base_bare = named
    names = list(shapes[0])
    kept, rejects = (
        _scratch_name(dialect, dialect.relation(write.contract.target), base_bare, suffix)
        for suffix in ("raw", "chk")
    )
    try:
        chunks = batches(rows, tuple(names), BATCH_VALUES, label=label)
        found = stage_rows(conn, dialect, write, chunks, label, (kept, rejects))
        over = exceeded_limits(write.load_rules, found.counts, found.source)
        written = "nothing was written"
        if write.load_rules and not (over and write.skip_rejects_over_limit):
            saved = _save_landing_rejects(conn, dialect, write, rejects, names, found.rejected)
            conn.commit()
            written = f"the target was not written; the rows are in {saved}"
            fault_point("landing.after_rejects")
        if over:
            raise over_limit(label, over, (found.source, found.counts, written), found.reasons)
        landed = found.source - found.rejected
        _publish_source(conn, dialect, write, kept, shapes, landed)
        return LandingResult(landed, found.rejected, found.counts, bool(write.load_rules))
    finally:
        _cleanup_scratch(conn, dialect, label, (rejects, kept))


def _cleanup_scratch(
    conn: Connection, dialect: WarehouseDialect, label: str, tables: Iterable[str]
) -> None:
    """Drop scratch tables without letting a cleanup error mask the caller's exception."""
    try:
        conn.rollback()
    except SQLAlchemyError as error:
        logger.error("%s: rollback before scratch cleanup failed: %s", label, error)
    for tbl in tables:
        try:
            dialect.drop_scratch(conn, tbl)
        except SQLAlchemyError as error:
            logger.error("%s: failed to drop scratch table %s: %s", label, tbl, error)
    try:
        conn.commit()
    except SQLAlchemyError as error:
        logger.error("%s: commit after scratch cleanup failed: %s", label, error)


def _screen_landing(
    conn: Connection,
    dialect: WarehouseDialect,
    write: LandingWrite,
    stage: str,
    meta: tuple[
        Mapping[str, str],
        Mapping[str, str],
        Mapping[str, str],
        frozenset[str],
        dict[str, int],
    ],
    batch: tuple[int, str, str, list[str]],
) -> tuple[str, int, tuple[LoadRuleCount, ...]]:
    kinds, actual, declared_map, native_cols, flag_positions = meta
    source_count, base_bare, label, scratch_tables = batch
    target = write.contract.target
    names = list(kinds)
    meta_cols = dialect.read_metadata(conn, target).columns
    not_null = dialect.erasure_required_columns(conn, target, meta_cols) | set(
        write.contract.not_null
    )
    source_types = {
        n.lower(): (kinds[n] if n.lower() in native_cols else dialect.string_type) for n in names
    }
    shape = ScreenShape(
        names=names,
        source_types=source_types,
        target_types=dict(declared_map),
        physical_types=dict(actual),
        not_null=not_null,
        keys=[],
        flag_positions=flag_positions,
    )
    body, _, mods = build_screening_sql(dialect, conn, stage, write.load_rules, shape)
    dialect.prepare_screening(conn, body)
    checked_ref = _scratch_name(dialect, target, base_bare, "chk")
    checked, chk_ddl = dialect.scratch_ddl(checked_ref, body)
    scratch_tables.append(checked)
    conn.execute(text(f"DROP TABLE IF EXISTS {checked}"))
    conn.execute(text(chk_ddl))

    def _run(
        sql: str, params: Mapping[str, object] | None = None, *, step: str = ""
    ) -> CursorResult[tuple[object, ...]]:
        return conn.execute(text(sql), params or {})

    counts = collect_counts(_run, checked, mods)
    fail_rows = sum(c.row_count for c in counts if c.action == LoadAction.FAIL)
    rejected = sum(c.row_count for c in counts if c.action == LoadAction.REJECT)
    if fail_rows > 0:
        raise fail_error(_run, dialect, label, checked, counts, source_count)
    over = exceeded_limits(write.load_rules, counts, source_count)
    if over:
        if write.skip_rejects_over_limit:
            raise over_limit_error(
                _run, dialect, label, checked, over, (source_count, counts, "nothing was written")
            )
        rejects = _save_landing_rejects(conn, dialect, write, checked, names, rejected)
        conn.commit()
        raise over_limit_error(
            _run,
            dialect,
            label,
            checked,
            over,
            (source_count, counts, f"the target was not written; the rows are in {rejects}"),
        )
    if write.load_rules or rejected > 0:
        _save_landing_rejects(conn, dialect, write, checked, names, rejected)
        conn.commit()
        fault_point("landing.after_rejects")
    fits = ", ".join(f"etl_val_{i} AS {name}" for i, name in enumerate(names))
    kept_subquery = f"(SELECT {fits} FROM {checked} WHERE etl_action IS NULL)"
    return kept_subquery, rejected, counts


def _save_landing_rejects(
    conn: Connection,
    dialect: WarehouseDialect,
    write: LandingWrite,
    checked: str,
    names: list[str],
    rejected: int,
) -> str:
    target = write.contract.target
    present = _existing_reject_columns(conn, dialect, target)
    return save_rejects(
        RejectSaveRequest(
            dialect=dialect,
            target=target,
            checked=checked,
            names=names,
            rejected=rejected,
            stamp=_stamp(write),
            task_run_id=write.task_run_id,
            existing_columns=present,
            run_query=lambda sql, params=None, *, step="": conn.execute(text(sql), params or {}),
            create_side_table=lambda tbl, sql: dialect.backup_table(conn, tbl, f"({sql}) etl_src"),
            scope=RejectScope(write.contract.task_id, write.item_key),
        )
    )


def _publish_source(
    conn: Connection,
    dialect: WarehouseDialect,
    write: LandingWrite,
    source_relation: str,
    shapes: tuple[Mapping[str, str], Mapping[str, str]],
    landed: int,
) -> None:
    target = write.contract.target
    conn.commit()
    dialect.prepare_landing_publication(conn)
    floor = writer_floor(target, write.task_run_id)
    base = checked_base(
        target,
        write.task_run_id,
        int(
            conn.execute(
                text(next_id_sql(dialect.relation(target))),
                {"floor": floor, "ceiling": floor + WRITER_SPAN},
            ).scalar_one()
        ),
        landed,
    )
    statements, parameters = publish_statements(conn, dialect, write, source_relation, shapes, base)
    fault_point("landing.before_publish")
    for sql in statements:
        conn.execute(text(sql), parameters)
    fault_point("landing.before_commit")
    conn.commit()
    fault_point("landing.after_commit")
