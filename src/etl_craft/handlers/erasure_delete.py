"""One erased table's write-ahead intent, atomic warehouse deletion and final outcome."""

from collections.abc import Iterator, Mapping

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.config import ConnectorConfig
from etl_craft.config.targets import active_catalog
from etl_craft.core.enums import Handler, SqlAction
from etl_craft.core.enums_protection import ProtectionKind
from etl_craft.core.erasure import ErasureSelection
from etl_craft.core.errors import HandlerError, SqlGuardError
from etl_craft.core.protection import ProtectionEvent
from etl_craft.core.text import pipe_list
from etl_craft.dialects.business_rules import quote_output_key
from etl_craft.dialects.warehouse.erasure import ErasureDelete, deletion_plan, selection_columns
from etl_craft.engine.repository.normalization import object_identity
from etl_craft.engine.repository.tasks import fetch_all_task_parameters
from etl_craft.engine.task_store import LocalTaskStore, TaskStore
from etl_craft.handlers.protection_recovery import committed, key_hashes, pending, recover
from etl_craft.handlers.resources import LocalLocker
from etl_craft.handlers.sql.session import Session
from etl_craft.warehouse.connection import warehouse_dialect

_CONTRACT_ACTIONS = frozenset({SqlAction.SCD1_MERGE, SqlAction.SCD2_MERGE})


def count_or_delete(
    engine: Engine,
    warehouse: Engine,
    config: ConnectorConfig,
    selection: ErasureSelection,
    *,
    dry_run: bool,
    store: TaskStore | None,
) -> int | None:
    """Keep keys out of errors, logs and events, including failed warehouse statements."""
    dialect = warehouse_dialect(config)
    selected = selection_columns(warehouse, dialect, selection)
    if not selected:
        return None
    try:
        with warehouse.begin() as conn:
            plan = deletion_plan(conn, dialect, selection.entry.table, selected)
            session = Session(
                conn,
                dialect,
                catalog=active_catalog(config),
                action=SqlAction.DELETE_ROWS,
                target_object=plan.target,
                task_run_id=0,
                params={},
            )
            session.cache_metadata(
                session.target,
                dialect.read_metadata(conn, dialect.erasure_metadata_table(plan.native)),
            )
            locker = LocalLocker(engine, config)
            event_store = (
                store
                if isinstance(store, LocalTaskStore)
                else LocalTaskStore.standalone(engine, config, locker)
            )
            session.protection_store = event_store
            params = {"erasure_value": selection.entry.value}
            try:
                if not dry_run:
                    recover(session, event_store)
                count = int(conn.execute(text(plan.count), params).scalar_one())
                if not dry_run and count:
                    names = {c.lower(): c for c, _ in session.target_columns()}
                    keys = tuple(
                        dict.fromkeys(
                            (*((names["ec_row_id"],) if "ec_row_id" in names else ()), *selected)
                        )
                    )
                    _intent(engine, config, session, plan, keys, params)
                    conn.execute(text(plan.statement(keys, dialect, conn)), params)
            finally:
                session.sweep()
        if not dry_run:
            committed(event_store, session.target, session.protection_requests)
        return count
    except SqlGuardError:
        raise
    except (SQLAlchemyError, HandlerError) as error:
        raise HandlerError(
            f"{selection.entry.table} columns {selected}, entry {selection.entry.key_hmac}: "
            f"row-level deletion failed ({type(error).__name__}); expected a table supporting "
            "transactional DELETE (Iceberg format version 2 "
            "or later); correct its format/permissions "
            "or restore the connection and retry erasure. Parameters are withheld"
        ) from None


def _contract_keys(engine: Engine, config: ConnectorConfig, session: Session) -> tuple[str, ...]:
    """Read the protected target's business key from its published SCD merge contract."""
    columns = {c.lower(): c for c, _ in session.target_columns()}
    catalog = active_catalog(config)
    sqlglot_dialect = session.dialect.sqlglot_dialect
    target_id = object_identity(session.target, catalog, sqlglot_dialect)
    target_key = tuple(str(part).lower() for part in target_id)
    contracts: set[tuple[str, ...]] = set()
    with engine.connect() as conn:
        all_params = fetch_all_task_parameters(conn, Handler.SQL)
    for params in all_params.values():
        if params.get("SQL_ACTION") not in _CONTRACT_ACTIONS:
            continue
        target_ref = params.get("TARGET_OBJECT")
        if not target_ref:
            continue
        try:
            candidate = object_identity(target_ref, catalog, sqlglot_dialect)
        except ValueError:
            continue
        if tuple(str(part).lower() for part in candidate) != target_key:
            continue
        key_cols = tuple(c.lower() for c in pipe_list(params.get("MERGE_KEY")))
        if key_cols:
            contracts.add(key_cols)
    if not contracts:
        raise SqlGuardError(
            f"{session.target}: no published SCD merge contract found (found none); "
            "expected one active SCD1_MERGE or SCD2_MERGE task defining MERGE_KEY for this "
            "protected target; deploy the table contract before erasing"
        )
    if len(contracts) > 1:
        competing = ", ".join("|".join(keys) for keys in sorted(contracts))
        raise SqlGuardError(
            f"{session.target}: ambiguous published SCD merge contracts "
            f"(found competing MERGE_KEY sets: {competing}); "
            "expected one unambiguous MERGE_KEY contract for this protected target; "
            "resolve the duplicate task contracts and redeploy before erasing"
        )
    key_set = next(iter(contracts))
    missing = [col for col in key_set if col not in columns]
    if missing:
        raise SqlGuardError(
            f"{session.target}: published MERGE_KEY column(s) {', '.join(missing)} not found "
            f"in target columns; expected all MERGE_KEY columns ({'|'.join(key_set)}) on the "
            "table; deploy the matching table contract before erasing"
        )
    return tuple(columns[col] for col in key_set)


def _intent(
    engine: Engine,
    config: ConnectorConfig,
    session: Session,
    plan: ErasureDelete,
    physical: tuple[str, ...],
    params: Mapping[str, object],
) -> None:
    """Prove exact row absence and retain whole-key deletion evidence for doctor."""
    from itertools import chain

    if session.protection_active is False:
        return
    if "ec_protection" not in {c.lower() for c, _ in session.target_columns()}:
        return
    business = _contract_keys(engine, config, session)

    def events(keys: tuple[str, ...], whole: bool) -> Iterator[ProtectionEvent]:
        step = "fingerprint exact erasure keys"
        if session.dialect.standard_sql:
            where = plan.selected_rows(keys, whole=whole)
            with key_hashes(session, keys, step=step, where=where, **params) as pages:
                for key in chain.from_iterable(pages):
                    yield ProtectionEvent(ProtectionKind.ERASURE, key, keys, (None,) * len(keys))
            return
        hashed = session.hash(
            [f"t.{quote_output_key(c, session.dialect.sqlglot_dialect)}" for c in keys], keys
        )
        sql = (
            plan.fully_selected_hashes(hashed, keys, session.dialect)
            if whole
            else plan.hashes(hashed)
        )
        sql += " AND t.EC_PROTECTION IS NOT NULL"
        for key in session.run(sql, params, step=step).scalars():
            yield ProtectionEvent(ProtectionKind.ERASURE, str(key), keys, (None,) * len(keys))

    store = session.protection_store
    assert store is not None
    pending(
        store,
        session.target,
        chain(events(physical, False), events(business, True) if business != physical else ()),
        session.protection_requests,
    )
