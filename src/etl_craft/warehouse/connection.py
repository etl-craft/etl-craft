"""Connecting to the warehouse.

The warehouse can be any database SQLAlchemy has a dialect for. Its driver is never imported
here: at each new connection, the creator builds a SQLAlchemy URL carrying the credential and
asks that URL's own dialect to connect. That URL is never the engine's logged one, so a
credential never appears in logs. How the credential is presented (URL username and password,
URL query, or driver arguments) is each warehouse dialect's ``present``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import replace
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.exc import NoSuchModuleError, SQLAlchemyError

from etl_craft.config import ConnectionProfile, ConnectorConfig, profile_secret
from etl_craft.config.resolve import resolve_named_secret
from etl_craft.config.targets import WarehouseUrl, active_catalog, parse_warehouse_url
from etl_craft.core.enums import TableFormat, enum_value
from etl_craft.core.errors import ConfigurationError, LockTimeoutError, SqlGuardError
from etl_craft.core.ownership import ResourceLocker
from etl_craft.core.text import public_url_query, qualify
from etl_craft.dialects import credentials
from etl_craft.dialects.warehouse import WarehouseDialect, resolve

logger = logging.getLogger(__name__)

READ_ONLY_WAIT_SECONDS = 30
"""How long a read-only check (``validate``, ``doctor``) waits for a single-writer warehouse."""

WAREHOUSE_LOCK_KEY = 0x657463_7761
"""The Engine DB lock that queues writers of a single-writer warehouse."""

ICEBERG_CONNECTORS = frozenset({"iceberg"})


_TASK_ENGINES: ContextVar[tuple[ExitStack, dict[tuple[int, str | None], Engine]] | None] = (
    ContextVar("warehouse_task_engines", default=None)
)


@contextmanager
def warehouse_task() -> Iterator[None]:
    """Dispose task connections before releasing their single-writer reservations."""
    with ExitStack() as stack:
        token = _TASK_ENGINES.set((stack, {}))
        try:
            yield
        finally:
            _TASK_ENGINES.reset(token)


def release_task_warehouse() -> None:
    """Dispose this task's connections and release its reservations now, before the task ends."""
    scope = _TASK_ENGINES.get()
    if scope is not None:
        stack, engines = scope
        stack.close()
        engines.clear()


def discard_task_connections(tag: str) -> None:
    """Drop this task's pooled connections labelled ``tag`` once their sessions were ended.

    A task's engine skips checkout pings, so its pool would hand an ended session to the next
    statement. A connection still in use never returns to the new pool.
    """
    scope = _TASK_ENGINES.get()
    if scope is None:
        return
    # A copy: a stop signal runs this while another item's thread may open an engine.
    for (_, engine_tag), engine in tuple(scope[1].items()):
        if engine_tag == tag:
            engine.dispose()


def _active_profile(config: ConnectorConfig) -> ConnectionProfile:
    if config.warehouse is None:
        raise ConfigurationError(
            "no Warehouse section configured in craft-connector.yml — nothing to connect to"
        )
    return config.warehouse


def warehouse_target_label(config: ConnectorConfig) -> str:
    """Return a credential-free ``profile (host)`` label for warehouse failure messages."""
    profile = _active_profile(config)
    url = parse_warehouse_url(profile.jdbc_url)
    location = f"host {url.host}" if url.host else (url.path or url.dialect)
    return f"warehouse profile {profile.name!r} ({location})"


def warehouse_dialect(config: ConnectorConfig) -> WarehouseDialect:
    """Return the dialect the active warehouse profile and the default table format select."""
    url = parse_warehouse_url(_active_profile(config).jdbc_url)
    return resolve(url.dialect, config.warehouse_table_format).bound(url.drivername)


def task_warehouse_dialect(config: ConnectorConfig, params: Mapping[str, str]) -> WarehouseDialect:
    """Resolve the task's storage format with the same restrictions as task execution."""
    assert config.warehouse is not None
    default = config.warehouse_table_format
    written = (params.get("TABLE_FORMAT") or "").strip()
    table_format = enum_value(
        TableFormat,
        written or default,
        SqlGuardError(f"TABLE_FORMAT={written!r} is not one of {', '.join(TableFormat)}"),
    )
    url = parse_warehouse_url(config.warehouse.jdbc_url)
    dialect = resolve(url.dialect, table_format)
    if not dialect.spec.per_task_format and table_format != default:
        raise SqlGuardError(
            f"on {dialect.spec.display_name} the table format is fixed by the connection "
            f"(Warehouse.Table_format={default}); TABLE_FORMAT={written} cannot change it"
        )
    return dialect.bound(url.drivername)


def warehouse_relation(config: ConnectorConfig, table: str) -> str:
    """Return how SQL names ``table``; a generic warehouse has one database only."""
    dialect, active = warehouse_dialect(config), active_catalog(config)
    full = qualify(table, active)
    database = full.split(".")[0]
    if dialect.standard_sql and database.lower() != active.lower():
        raise SqlGuardError(
            f"{table} is in database {database}; a generic warehouse works only in the database "
            f"its Jdbc_url names ({active}); write the table as schema.table"
        )
    return dialect.relation(full)


def build_warehouse_engine(
    config: ConnectorConfig, *, session_tag: str | None = None, **engine_kwargs: Any
) -> Engine:
    """Build a SQLAlchemy engine for the active warehouse profile.

    The profile is checked against its dialect first, so a missing auth field fails before
    any connection. Each new connection authenticates afresh and runs the dialect's
    ``on_connect``; pools using a minted credential are recycled before it expires.
    """
    profile = _active_profile(config)
    dialect = warehouse_dialect(config)
    url = parse_warehouse_url(profile.jdbc_url)
    secret = profile_secret(config, profile)
    tag_args = dialect.session_tag_args(session_tag) if session_tag is not None else {}
    connect = warehouse_creator(dialect, profile, secret, url, tag_args)

    def creator() -> Any:
        connection_profile = profile
        if name := profile.extra.get("s3_secret"):
            connection_profile = replace(
                profile,
                extra={**profile.extra, "s3_secret": resolve_named_secret(config, str(name))},
            )
        dbapi_connection = connect()
        try:
            dialect.on_connect(dbapi_connection, connection_profile, secret)
        except BaseException:
            dbapi_connection.close()
            raise
        return dbapi_connection

    engine_kwargs.setdefault("hide_parameters", True)
    engine_kwargs.setdefault("isolation_level", None)
    engine_kwargs.setdefault("pool_pre_ping", _TASK_ENGINES.get() is None)
    if profile.auth_mode in credentials.MINTED_AUTH_MODES:
        engine_kwargs.setdefault("pool_recycle", credentials.MINTED_CREDENTIAL_POOL_RECYCLE_SECONDS)
    logged_url = URL.create(
        dialect.sqlalchemy_driver or url.drivername,
        username=profile.user or None,
        host=url.host,
        port=url.port,
        database=url.path or url.database,
        query=public_url_query(url.query),
    )
    try:
        return create_engine(logged_url, creator=creator, **engine_kwargs)
    except (NoSuchModuleError, ImportError) as error:
        if url.driver is not None:
            raise ConfigurationError(
                f"Project {config.project!r}: Warehouse Jdbc_url names the SQLAlchemy dialect "
                f"{url.driver!r}, which cannot be loaded here ({error}); install the package that "
                "provides it, and its database driver, in the environment that runs etl-craft"
            ) from error
        if url.dialect not in {"duckdb", "trino", "snowflake", "databricks"}:
            raise
        extra = f"etl-craft[{url.dialect}]"
        raise ConfigurationError(
            f"Project {config.project!r}: the {url.dialect} warehouse requires {extra}. "
            f"Install {extra} or use a project image that includes it."
        ) from error


def warehouse_creator(
    dialect: WarehouseDialect,
    profile: ConnectionProfile,
    secret: str,
    url: WarehouseUrl,
    tag_args: Mapping[str, Any] | None = None,
) -> Callable[[], Any]:
    """Return a function that opens one authenticated DBAPI connection to the warehouse.

    An embedded warehouse (a DuckDB file) is addressed by its path; a server keeps its host,
    port and query whatever the auth mode.
    """

    def connect() -> Any:
        presented = dialect.present(profile, secret, url)
        if url.path:
            connection_url = URL.create(drivername=url.drivername, database=url.path)
        else:
            connection_url = URL.create(
                drivername=url.drivername,
                username=presented.username,
                password=presented.password,
                host=url.host,
                port=url.port,
                database=url.database,
                query={**url.query, **presented.query},
            )
        options = {**presented.connect_args, **deepcopy(dialect.session_connect_args)}
        for key, value in (tag_args or {}).items():
            if isinstance(value, dict) and isinstance(options.get(key), dict):
                options[key] = {**options[key], **value}
            else:
                options[key] = value
        return dbapi_connect(connection_url, options)

    return connect


def dbapi_connect(url: URL, extra: dict[str, Any] | None = None) -> Any:
    """Open one raw DBAPI connection through ``url``'s own SQLAlchemy dialect.

    The dialect's ``connect`` is used rather than the driver's, because a dialect may do its
    own setup there (DuckDB's parses its configuration and loads extensions). ``extra`` is
    added after the dialect's own connect arguments, for settings that must never travel in a
    URL, such as a private key's path and passphrase.
    """
    dialect_cls = url.get_dialect()
    # `dbapi=` belongs to DefaultDialect, which every real dialect subclasses.
    dialect = dialect_cls(dbapi=dialect_cls.import_dbapi())  # type: ignore[call-arg]
    cargs, cparams = dialect.create_connect_args(url)
    if extra:
        cparams.update(extra)
    return dialect.connect(*cargs, **cparams)


def is_single_writer(config: ConnectorConfig) -> bool:
    """Whether the configured warehouse admits only one writing process at a time.

    A warehouse whose dialect cannot be resolved raises ``ConfigurationError`` naming the
    setting, rather than being treated as one that admits many writers.
    """
    if config.warehouse is None:
        return False
    return warehouse_dialect(config).single_writer


def is_in_memory(config: ConnectorConfig) -> bool:
    """Whether the configured warehouse is an in-memory DuckDB database.

    Every task runs in its own process, so each would see its own empty database; ``doctor``
    refuses such a configuration.
    """
    if config.warehouse is None:
        return False
    try:
        dialect = warehouse_dialect(config)
        url = parse_warehouse_url(config.warehouse.jdbc_url)
    except ConfigurationError:
        return False
    return dialect.spec.tables_in_database_file and url.path == ":memory:"


@contextmanager
def single_writer_lock(
    config: ConnectorConfig, locks: ResourceLocker | None = None, *, wait_seconds: float = 0
) -> Iterator[None]:
    """Queue behind other writers when the warehouse admits one writing process; else nothing.

    The lock is held in the Engine DB, which every process that could contend can reach,
    including agents reaching it through the API. Waiters use notifications and a bounded
    polling fallback rather than warehouse lock errors. Zero selects the default wait; a
    ``LockTimeoutError`` says another task is still using the warehouse. A task whose own
    script writes to the warehouse is wrapped in this lock too, without an engine being opened
    for it.
    """
    if locks is None or not is_single_writer(config):
        yield
        return
    with ExitStack() as stack:
        try:
            stack.enter_context(locks.hold(WAREHOUSE_LOCK_KEY, "warehouse", wait_seconds))
        except LockTimeoutError as error:
            raise LockTimeoutError(
                f"the warehouse allows only one writing process at a time; {error}"
            ) from error
        yield


@contextmanager
def open_warehouse(
    config: ConnectorConfig,
    locks: ResourceLocker | None = None,
    *,
    wait_seconds: float = 0,
    session_tag: str | None = None,
    standard_sql: bool = False,
    **engine_kwargs: Any,
) -> Iterator[Engine]:
    """Open the warehouse for one unit of work, queued behind other writers where needed.

    This is how the engine reaches the warehouse. For a warehouse that accepts concurrent
    writers it takes no lock, so waves stay fully parallel. Within a task the engine is
    reused, and disposed before the task releases its warehouse reservation.

    ``standard_sql`` says the caller sends a generic warehouse standard SQL only; any other
    caller is refused there, before a statement written for a supported warehouse reaches it.
    """
    if not standard_sql and warehouse_dialect(config).standard_sql:
        raise ConfigurationError(
            f"{warehouse_target_label(config)}: this operation is not available on a generic "
            "warehouse, which is reached with standard SQL only; use a supported warehouse for it"
        )
    scope = _TASK_ENGINES.get()
    tag = locks.session_tag if locks is not None else session_tag
    if scope is not None:
        stack, engines = scope
        key = (id(config), tag)
        if key not in engines:
            stack.enter_context(single_writer_lock(config, locks, wait_seconds=wait_seconds))
            engines[key] = build_warehouse_engine(config, session_tag=tag, **engine_kwargs)
            stack.callback(engines[key].dispose)
        yield engines[key]
        return
    with single_writer_lock(config, locks, wait_seconds=wait_seconds):
        warehouse_engine = build_warehouse_engine(config, session_tag=tag, **engine_kwargs)
        try:
            yield warehouse_engine
        finally:
            warehouse_engine.dispose()


def verify_iceberg_catalog(config: ConnectorConfig, warehouse_engine: Engine) -> str | None:
    """Check that a Trino warehouse's catalog stores Iceberg tables; return the problem, or None.

    Trino's table format comes from the catalog, and a deployment often has several. A URL
    naming a Hive catalog would have the engine create Hive tables while treating them as
    Iceberg, so ``doctor`` checks it. Every other warehouse returns ``None``: its format is
    fixed by the connection.
    """
    if config.warehouse is None:
        return None
    query = warehouse_dialect(config).catalog_connector_sql
    catalog = parse_warehouse_url(config.warehouse.jdbc_url).catalog
    if query is None or not catalog:
        return None
    try:
        with warehouse_engine.connect() as conn:
            row = conn.execute(text(query), {"name": catalog}).first()
    except SQLAlchemyError as error:
        return f"could not check whether catalog {catalog!r} is an Iceberg catalog: {error}"
    if row is None:
        return f"catalog {catalog!r} does not exist on this Trino server"
    connector = str(row.connector_name)
    if connector not in ICEBERG_CONNECTORS:
        return (
            f"catalog {catalog!r} is a {connector!r} catalog, not an Iceberg catalog — the "
            "engine would create tables there while treating them as Iceberg. Point the "
            "Warehouse at an Iceberg catalog."
        )
    return None


def warehouse_schema_problem(config: ConnectorConfig, warehouse_engine: Engine) -> str | None:
    """Return why the warehouse profile's ``schema`` cannot be used, or ``None``.

    It must already exist in the profile's catalog: the engine never creates warehouse schemas.
    """
    profile = _active_profile(config)
    if not profile.schema:
        return "the Warehouse profile names no schema"
    catalog = active_catalog(config)
    with warehouse_engine.connect() as conn:
        found = warehouse_dialect(config).schema_exists(conn, catalog, profile.schema)
    if not found:
        return (
            f"the Warehouse schema {catalog}.{profile.schema} does not exist; create it first — "
            "etl-craft does not create warehouse schemas"
        )
    return None
