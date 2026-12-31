"""``HANDLER=SQL``: wrap the task's read-only SELECT in one of nine actions on the warehouse.

The task supplies a SELECT, inline in ``SELECT_QUERY`` or as a file under the project's
``sql_scripts/`` in ``SCRIPT_FILE``, and names its ``SQL_ACTION`` and ``TARGET_OBJECT``; the
engine owns every write. The parameters are checked first (``spec``), then the action uses the
warehouse's transaction or publication strategy (``actions``), with every statement logged
(``session``).
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace

from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.config import ConnectorConfig
from etl_craft.config.targets import active_catalog
from etl_craft.core.actor import Actor
from etl_craft.core.enums import ActorKind, RefreshType, SqlAction
from etl_craft.core.enums_privacy import ErasureAction
from etl_craft.core.erasure import ErasureFilter, HostErasure
from etl_craft.core.errors import ConfigurationError, HandlerError, SqlGuardError
from etl_craft.core.faults import fault_point
from etl_craft.core.redaction import mask_text, registering
from etl_craft.core.run_filters import reads_since
from etl_craft.core.text import qualify as qualify
from etl_craft.dialects.warehouse import WarehouseDialect
from etl_craft.dialects.warehouse.uploads import writer_parameters
from etl_craft.engine import locks
from etl_craft.engine.erasure_inputs import locked_inputs
from etl_craft.engine.repository.offsets import StoredOffset
from etl_craft.engine.task_store import LocalTaskStore, TargetPublication, TaskState, TaskStore
from etl_craft.engine.timestamp_windows import WindowDefinition
from etl_craft.handlers.registry import HandlerResult, TaskContext, task_project, task_store
from etl_craft.handlers.sql.actions import ACTIONS
from etl_craft.handlers.sql.context import ActionContext
from etl_craft.handlers.sql.protection import (
    Protection,
    ProtectionRequest,
    for_task,
    refuse_evidence_target,
)
from etl_craft.handlers.sql.row_ids import task_run_counts
from etl_craft.handlers.sql.session import Session
from etl_craft.handlers.sql.spec import MERGES as MERGES
from etl_craft.handlers.sql.spec import SqlTask, lifecycle_conflict, read_sql_task
from etl_craft.handlers.sql.standard import run_standard
from etl_craft.handlers.sql.watermarks import source_pipelines
from etl_craft.warehouse.connection import (
    open_warehouse,
    task_warehouse_dialect,
    warehouse_target_label,
    warehouse_task,
)

logger = logging.getLogger(__name__)


@task_project
def run(context: TaskContext, engine_db: Engine | TaskStore) -> HandlerResult:
    """Run the SQL task described by ``context`` and return its counts."""
    store = task_store(context, engine_db)
    task = read_sql_task(context)
    config = context.config
    dialect = _checked_dialect(context, task)
    catalog = active_catalog(config)
    logger.info(
        "%s %s from %s on %s",
        task.action,
        qualify(task.target_object, catalog),
        task.source,
        dialect.spec.display_name,
    )
    # Keep computed ROW_ID allocation and every target write under the same lock.
    lock = locks.target(task.target_object, catalog)
    with (
        store.hold(lock.key, lock.name, 30),
        warehouse_task(),
        open_warehouse(config, store, standard_sql=True) as warehouse,
    ):
        state = _read_state(task, context, store)
        task = _positioned_task(task, context, store, state)
        task = _rule_filtered_task(task, context, state, dialect)
        if context.started_at is None:
            raise SqlGuardError(
                f"{context.pipeline_code}.{context.task_code}: recorded start is NULL; "
                "expected the Engine DB attempt start; start the task through etl-craft run"
            )
        warehouse_label = warehouse_target_label(config)
        with _connect_warehouse(warehouse, dialect, warehouse_label) as conn:
            session = Session(
                conn,
                dialect,
                catalog=catalog,
                action=task.action,
                target_object=task.target_object,
                task_run_id=context.task_run_id,
                params=context.task_params,
            )
            session.warehouse_label = warehouse_label
            session.protection_store = store
            session.uploads, session.bindings = context.uploads, writer_parameters(context.uploads)
            if not dialect.temporary_tables or dialect.replace_strategy != "transactional":
                _drop_scratch_leftovers(session, store)
            task, erased = _erasure_filtered(task, session, store, config)
            _recover_protection(session, store)
            action = ActionContext(
                task=task,
                context=context,
                store=store,
                user=context.writer,
                now=context.started_at,
                state=state,
                uploads=context.uploads,
            )
            with registering(*erased):
                outcome = _apply(session, action)
            if context.attempt > 1 and isinstance(outcome, HandlerResult):
                outcome = task_run_counts(session, task, outcome)
            conn.commit()
        from etl_craft.handlers.protection_recovery import committed

        committed(store, session.target, session.protection_requests)
        if task.action == SqlAction.SCD1_MERGE:
            fault_point("sql.scd1.after_commit")
        elif task.action == SqlAction.SCD2_MERGE:
            fault_point("sql.scd2.after_commit")
        if isinstance(outcome, SqlGuardError):
            raise outcome
        _publish(session, store)
    return replace(outcome, offset=session.watermark_to) if task.watermark is not None else outcome


@contextmanager
def _connect_warehouse(
    warehouse: Engine, dialect: WarehouseDialect, warehouse_label: str
) -> Iterator[Connection]:
    """Open a warehouse connection, wrapping driver errors with profile and host."""
    try:
        conn: Connection = warehouse.connect()
    except (SQLAlchemyError, OSError) as error:
        cause = getattr(error, "orig", None) or error
        detail = str(cause).strip().splitlines()[0] if str(cause).strip() else repr(cause)
        failure = HandlerError(
            f"{warehouse_label}: connection failed: {type(cause).__name__}: {mask_text(detail)}; "
            "check the warehouse host, port and credentials"
        )
        sensitive = mask_text(str(error)) != str(error)
        failure.failure_evidence = dialect.classify_failure(error)
        raise failure from (None if sensitive else error)
    with conn:
        yield conn


def _drop_scratch_leftovers(session: Session, store: TaskStore) -> None:
    """Drop recorded scratch leftovers under the target lock before starting new work."""
    from sqlalchemy.exc import SQLAlchemyError

    from etl_craft.core.errors import HandlerError
    from etl_craft.core.redaction import mask_text

    for scratch_object in store.scratch_leftovers(session.target):
        logger.info(
            "%s %s: dropping leftover scratch table %s",
            session.action,
            session.target,
            scratch_object,
        )
        try:
            session.dialect.drop_scratch(session.conn, scratch_object)
            session.conn.commit()
        except SQLAlchemyError as error:
            cause = getattr(error, "orig", None) or error
            detail = mask_text(
                str(cause).strip().splitlines()[0] if str(cause).strip() else repr(cause)
            )
            raise HandlerError(
                f"{session.action} {session.target}: could not drop leftover scratch table "
                f"{scratch_object}: {type(cause).__name__}: {detail}; "
                f"restore warehouse access or drop {scratch_object} on the warehouse, then retry"
            ) from error
        store.record_scratch_leftover(session.target, scratch_object, dropped=True)


def _erasure_filtered(
    task: SqlTask, session: Session, store: TaskStore, config: ConnectorConfig
) -> tuple[SqlTask, tuple[str, ...]]:
    """Apply active registrations at this locked target only."""
    from etl_craft.dialects.business_rules import quote_output_key
    from etl_craft.handlers.sql.spec import WRITERS

    if config.privacy_hmac_secret is None or task.select_sql is None or task.action not in WRITERS:
        return task, ()
    filters = _locked_filters(store, config, task.target_object)
    if not filters:
        return task, ()
    if session.dialect.standard_sql:
        raise SqlGuardError(
            f"{session.target}: {len(filters)} active erasure registration(s) apply to this "
            "target, which a generic warehouse cannot filter; lift them or load the target on a "
            "supported warehouse"
        )
    _require_nullable(session, task, filters)
    keys = tuple(key for erased in filters for key in erased.keys)
    with registering(*keys):
        columns = _output_types(session, task.select_sql)
    types = {name.lower(): kind for name, kind in columns}
    names = {name.lower(): name for name, _ in columns}
    conditions: list[str] = []
    projections: dict[str, str] = {}
    for index, erased in enumerate(filters):
        name = erased.column.lower()
        kind = types.get(name)
        if kind is None:
            raise SqlGuardError(
                f"{session.target}: erasure registers column {erased.column}, but the SELECT "
                "does not return it; correct the SELECT or lift the erasure entry"
            )
        column = quote_output_key(names[name], session.dialect.sqlglot_dialect)
        values = _erasure_bindings(session, erased, index, kind)
        if erased.action == ErasureAction.DROP:
            conditions.append(f"({column} IS NULL OR {column} NOT IN ({values}))")
        else:
            projections[name] = (
                f"CASE WHEN {column} IN ({values}) THEN CAST(NULL AS {kind}) "
                f"ELSE {column} END AS {column}"
            )
    dialect = session.dialect.sqlglot_dialect
    projection = ", ".join(
        projections.get(name.lower(), quote_output_key(name, dialect)) for name, _ in columns
    )
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    filtered = f"SELECT {projection} FROM ({task.select_sql}) etl_erased{where}"
    return replace(task, select_sql=filtered), keys


def _locked_filters(
    store: TaskStore, config: ConnectorConfig, target: str
) -> tuple[ErasureFilter, ...]:
    from etl_craft.engine.protection_events import target_identity

    if isinstance(store, LocalTaskStore):
        with store.engine.connect() as conn:
            filters = locked_inputs(conn, target_identity(config, target)[1])
        if filters:
            store.admit_target(target)
        return filters
    if isinstance(store, HostErasure):
        return store.locked_erasure_inputs(locks.target(target, active_catalog(config)).key)
    raise SqlGuardError(f"{target}: this task store cannot read erasure inputs; run the task")


def _require_nullable(session: Session, task: SqlTask, filters: tuple[ErasureFilter, ...]) -> None:
    anonymized = {item.column.lower() for item in filters if item.action == ErasureAction.ANONYMIZE}
    if not anonymized:
        return
    required = session.erasure_required_columns() | {key.lower() for key in task.merge_key}
    if blocked := anonymized & required:
        columns = ", ".join(sorted(blocked))
        raise SqlGuardError(
            f"{session.target}.{columns}: registered ANONYMIZE requires NULL, but the column "
            "cannot hold NULL; make the column nullable or register DROP"
        )


def _erasure_bindings(session: Session, erased: ErasureFilter, index: int, kind: str) -> str:
    from etl_craft.core.redaction import remember

    values = []
    for offset, key in enumerate(erased.keys):
        bind = f"erased_{index}_{offset}"
        session.bindings[bind] = remember(key)
        values.append(f"CAST(:{bind} AS {kind})")
    return ", ".join(values)


def _output_types(session: Session, select_sql: str) -> list[tuple[str, str]]:
    """Return the SELECT's column names and types, without reading any row."""
    described = session.describe_select(select_sql)
    if described is None:
        stage = session.create_scratch(
            session.scratch("erased"),
            f"SELECT * FROM ({select_sql}) etl_src WHERE 1 = 0",
            step="read the SELECT's column types for the erasure filter",
        )
        described = session.columns(stage)
        session.drop(stage)
    return list(described)


def _read_state(task: SqlTask, context: TaskContext, store: TaskStore) -> TaskState | None:
    """Read checkpoint, rule scopes and conflicting writers before executing SQL."""
    from etl_craft.core.rule_flags import parse_scopes
    from etl_craft.handlers.sql.spec import read_select

    raw, _ = read_select(context.config, context.task_params) if task.select_sql else ("", "")
    needed = (
        bool(parse_scopes(raw))
        or task.watermark is not None
        or reads_since(context.task_params)
        or task.action
        in {
            SqlAction.SETUP_TABLE,
            SqlAction.DROP_TABLE,
            SqlAction.APPEND_TABLE,
            SqlAction.OVERWRITE_TABLE,
            SqlAction.SCD1_MERGE,
            SqlAction.SCD2_MERGE,
        }
    )
    state = store.state(task.action) if needed else None
    if task.action in {SqlAction.SCD1_MERGE, SqlAction.SCD2_MERGE}:
        assert state is not None
        if (other := state.merge_conflict) is not None:
            writer = f"{context.pipeline_code}.{context.task_code} ({task.action})"
            raise SqlGuardError(lifecycle_conflict(task.target_object, (writer, other)))
    return state


def _rule_filtered_task(
    task: SqlTask, context: TaskContext, state: TaskState | None, dialect: WarehouseDialect
) -> SqlTask:
    """Expand recorded keys only after their successful upstream dependency committed."""
    from etl_craft.core.rule_flags import parse_scopes, placeholder
    from etl_craft.dialects.warehouse.rule_flags import key_set
    from etl_craft.handlers.sql.spec import read_select

    if task.select_sql is None:
        return task
    raw, _ = read_select(context.config, context.task_params)
    expanded = task.select_sql
    assert expanded is not None
    for scope in parse_scopes(raw):
        assert state is not None
        keys = state.rule_flags[scope.token]
        logger.info(
            "rule_flags statement scope: task=%s types=%s expanded_key_count=%d",
            scope.task,
            ",".join(scope.types),
            len(keys),
        )
        expanded = expanded.replace(placeholder(scope), key_set(dialect, keys), 1)
    return replace(task, select_sql=expanded)


def _recover_protection(session: Session, store: TaskStore) -> None:
    """Share the catalog read with ordinary mutations before inspecting pending work."""
    from etl_craft.handlers.protection_recovery import recover

    session.prime_target()
    recover(session, store)


def _publish(session: Session, store: TaskStore) -> None:
    """Publish changed contracts only after the warehouse commit."""
    if (
        session.publish_hash_version is not None
        or session.clear_hash_version
        or session.publish_view_statement is not None
    ):
        store.publish(
            TargetPublication(
                session.target,
                session.publish_hash_version,
                session.clear_hash_version,
                session.publish_view_statement,
            )
        )


def task_dialect(context: TaskContext) -> WarehouseDialect:
    """Choose the dialect: the warehouse connection and the task's table format.

    The format is the task's ``TABLE_FORMAT`` parameter, else ``Warehouse.Table_format``. Where
    the connection fixes the format (Trino, DuckDB over Iceberg), a task cannot choose another.
    """
    assert context.config.warehouse is not None
    return task_warehouse_dialect(context.config, context.task_params)


def _apply(session: Session, action: ActionContext) -> HandlerResult | SqlGuardError:
    """Apply the action and evidence, retaining quarantine-only failures until commit."""
    task = action.task
    refuse_evidence_target(session)
    try:
        if (
            task.action
            in {
                SqlAction.CREATE_TABLE,
                SqlAction.SETUP_TABLE,
                SqlAction.OVERWRITE_TABLE,
                SqlAction.SCD1_MERGE,
                SqlAction.SCD2_MERGE,
            }
            and session.target_columns()
        ):
            session.check_target_format()
        if session.dialect.standard_sql:
            return run_standard(session, action)
        if action.uploads and task.action in {SqlAction.SCD1_MERGE, SqlAction.SCD2_MERGE}:
            return _uploaded_merge(session, action)
        session.protection = for_task(session, task)
        result = ACTIONS[task.action](session, action)
        if session.protection is not None:
            result = replace(
                result,
                variables={
                    **result.variables,
                    "PROTECTED_ROWS": session.protection.prevented_rows,
                    "PROTECTED_VALUES": session.protection.prevented_values,
                },
            )
        return result
    except SqlGuardError as error:
        if error is not session.failure_to_commit:
            raise
        # The target is untouched; commit what was set aside, then fail.
        return error
    except HandlerError as error:
        from etl_craft.core.enums import FailureClass
        from etl_craft.core.enums_load_rules import SCREENED
        from etl_craft.handlers.sql.rejects import diagnose_write_failure

        evidence = error.failure_evidence or session.dialect.classify_failure(
            error.__cause__ or error
        )
        if (
            session.stage_built
            and task.action in SCREENED
            and not task.load_rules
            and evidence.kind != FailureClass.TRANSIENT
            and not isinstance(error.__cause__, (TimeoutError, ConnectionError))
        ):
            diagnose_write_failure(
                session,
                task,
                error,
                restage=lambda: action.build_stage(session),
            )
        raise
    finally:
        session.sweep()


def _checked_dialect(context: TaskContext, task: SqlTask) -> WarehouseDialect:
    """Return the task's warehouse dialect once its storage and upload protection are usable."""
    if context.config.warehouse is None:
        raise ConfigurationError("a SQL task needs a Warehouse section in craft-connector.yml")
    dialect = task_dialect(context)
    problem = dialect.unsupported_storage_problem(
        context.task_params
    ) or dialect.task_storage_problem(context.task_params)
    if problem is not None:
        raise SqlGuardError(problem)
    return dialect


def _uploaded_merge(session: Session, action: ActionContext) -> HandlerResult:
    """Commit each uploader's atomic target mutation before finalizing its hash-only intent."""
    context = action.context
    inputs = context.upload_inputs
    if tuple(u.upload_id for u in inputs) != tuple(u.upload_id for u in action.uploads):
        raise SqlGuardError(
            f"{context.pipeline_code}.{context.task_code}: upload account metadata differs; "
            "expected the run's recorded upload ids and accounts; reload the admitted task"
        )
    guard = Protection(session, action.task)
    guard.acquire()
    full = action.build_stage(session)
    if existing := for_task(session, action.task):
        guard = existing
    else:
        from etl_craft.core.actor import SYSTEM_ACTOR

        guard.enable(ProtectionRequest.create(SYSTEM_ACTOR, "enable upload protection"))
    session.protection = guard
    results = []
    protected_rows = protected_values = 0
    columns = ", ".join(name for name, _ in session.columns(full))
    for i, upload in enumerate(inputs):
        staged = session.scratch("upload")
        staged = session.create_scratch(
            staged,
            f"SELECT {columns} FROM {full} WHERE UPLOAD_ID=:upload_id_{i}",
            step=f"stage upload {upload.upload_id}",
        )
        if i:
            guard = Protection(session, action.task)
            guard.check()
            session.protection = guard
        guard.request = ProtectionRequest(
            Actor(upload.account, upload.actor_kind),
            f"upload {upload.upload_id}",
            "",
            action.now,
            upload.upload_id,
        )
        results.append(
            ACTIONS[action.task.action](
                session,
                replace(
                    action,
                    staged=staged,
                    user=upload.account,
                    respect_protection=upload.actor_kind != ActorKind.USER,
                ),
            )
        )
        protected_rows += guard.prevented_rows
        protected_values += guard.prevented_values
        session.conn.commit()

        from etl_craft.handlers.protection_recovery import committed

        assert session.protection_store is not None
        committed(session.protection_store, session.target, session.protection_requests)
        session.protection_requests.clear()
    guard.prevented_rows, guard.prevented_values = protected_rows, protected_values
    return _uploaded_counts(results, guard)


def _uploaded_counts(results: list[HandlerResult], guard: Protection) -> HandlerResult:
    """Sum per-file changes while reporting the final target size once."""
    counts = {}
    for name in (
        "source_count",
        "insert_count",
        "update_count",
        "delete_count",
        "reject_count",
        "duplicate_count",
    ):
        values = [getattr(result, name) for result in results]
        counts[name] = None if any(value is None for value in values) else sum(values)
    return HandlerResult(
        source_count=counts["source_count"],
        insert_count=counts["insert_count"],
        update_count=counts["update_count"],
        delete_count=counts["delete_count"],
        reject_count=counts["reject_count"],
        duplicate_count=counts["duplicate_count"],
        variables={
            "PROTECTED_ROWS": guard.prevented_rows,
            "PROTECTED_VALUES": guard.prevented_values,
        },
        load_rule_counts=tuple(c for r in results for c in r.load_rule_counts),
    )


def _positioned_task(
    task: SqlTask, context: TaskContext, store: TaskStore, state: TaskState | None
) -> SqlTask:
    """Freeze where the managed SELECT starts to read before executing or staging it."""
    since = reads_since(context.task_params)
    if task.watermark is None and not since:
        return (
            task
            if state is None
            else replace(task, load_rules=state.load_rules, declared_columns=state.declared)
        )
    assert state is not None
    if since and context.refresh_type != RefreshType.FULL:
        logger.info(
            "$$pipeline_run_id_filter reads the rows of this pipeline's runs %d to %d",
            state.since_run_id + 1,
            context.pipeline_run_id,
        )
    stored = None
    if task.watermark is not None:
        stored = None if context.backfill or context.full_refresh else state.offset
        if task.bounded:
            mark = task.watermark.start
            window = store.window(
                WindowDefinition(
                    StoredOffset(mark.datatype, mark.stored()),
                    source_pipelines(context.task_params),
                    context.backfill,
                    context.full_refresh,
                )
            )
            if window.held_by is not None:
                logger.warning(
                    "window high %s is held back by ended source attempt %s, whose warehouse "
                    "queries are not confirmed stopped; once the warehouse answers, the next "
                    "run confirms them, or run etl-craft reconcile for its pipeline",
                    window.high.isoformat(),
                    window.held_by,
                )
            stored = StoredOffset(
                mark.datatype, window.low.isoformat(), context.task_run_id, window.high
            )
    return read_sql_task(
        context,
        stored,
        since_run_id=state.since_run_id,
        load_rules=state.load_rules,
        declared_columns=state.declared,
    )
