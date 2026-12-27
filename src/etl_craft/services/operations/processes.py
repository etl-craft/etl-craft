"""Admission checks for the long-running controller and stateless API roles."""

import logging
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass, replace
from importlib.util import find_spec

from sqlalchemy.engine import Connection
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.core.actor import acting_as
from etl_craft.core.enums import ProcessRole
from etl_craft.core.errors import ConfigurationError, EtlCraftError, MigrationError
from etl_craft.dialects.engine import for_engine
from etl_craft.dialects.engine.guards import require_guards
from etl_craft.engine.metrics import state
from etl_craft.engine.notifications import check_notifications
from etl_craft.engine.process_reservations import (
    Allocation,
    reserve_process,
    task_capacity,
)
from etl_craft.services.operations.context import OperationContext
from etl_craft.services.operations.models import Health
from etl_craft.services.operations.requests import NoInput
from etl_craft.services.operations.schema_status import require_current_schema

logger = logging.getLogger(__name__)


def controller(ctx: OperationContext, request: NoInput) -> None:
    """Refuse to supervise with an Engine DB that does not match this package."""
    check_package_schema(ctx)
    check_notifications(ctx.config, ctx.engine)


def ui(ctx: OperationContext, request: NoInput) -> None:
    """Admit a stateless API copy only on a matching PostgreSQL Engine DB."""
    if find_spec("fastapi") is None or find_spec("uvicorn") is None:
        raise ConfigurationError(
            "etl-craft ui dependencies are missing; expected the ui extra; "
            "install `etl-craft[ui]` on this host"
        )
    check_package_schema(ctx, package_only=True)
    if not for_engine(ctx.engine).supports_api_replicas:
        raise ConfigurationError(
            f"{ctx.config.config_path}: Engine.Jdbc_url={ctx.config.engine.jdbc_url!r}; "
            "etl-craft ui requires PostgreSQL; use `etl-craft controller` with the ui extra "
            "for SQLite, or configure a PostgreSQL Engine DB"
        )
    check_notifications(ctx.config, ctx.engine)


def check_package_schema(
    ctx: OperationContext, connection: Connection | None = None, *, package_only: bool = True
) -> None:
    """Require the existing migration ledger to match this package before using it."""
    require_current_schema(ctx, connection, package_only=package_only)

    if connection is not None:
        require_guards(connection)
    else:
        with ctx.engine.connect() as conn:
            require_guards(conn)


@dataclass(frozen=True)
class NotReady:
    """An operator-safe reason this process cannot do its work."""

    message: str


STALLED_SECONDS = 300
"""How long the controller's loop may stand still, beyond an Engine DB outage it waits out."""


def probe(ctx: OperationContext) -> Health | NotReady:
    """Return process liveness, and that of a controller's loop, without the Engine DB."""
    metrics = state(ctx.engine)
    if metrics is not None and metrics.progress is not None:
        stalled = time.monotonic() - metrics.progress
        allowed = STALLED_SECONDS + ctx.config.limits.engine_db_outage_seconds
        if stalled > allowed:
            return NotReady(
                f"the controller has stood still for {stalled:.0f} s, expected at most "
                f"{allowed}; read its last log lines, then restart it"
            )
    return Health()


class ReadinessProbe:
    """Share one readiness check across overlapping requests to a listener."""

    def __init__(self, ctx: OperationContext, *, dedicated: bool = False) -> None:
        """Use the UI session reservation or the controller request pool."""
        self.ctx = ctx
        self.dedicated = dedicated
        self._lock = threading.Lock()
        self._pending: Future[Health | NotReady] | None = None

    def __call__(self) -> Health | NotReady:
        """Run a new check or return the result of the check in progress."""
        with self._lock:
            pending = self._pending
            if pending is None:
                pending = self._pending = Future()
                leader = True
            else:
                leader = False
        if not leader:
            return pending.result()
        try:
            result = self._check()
            pending.set_result(result)
            return result
        except BaseException as error:
            pending.set_exception(error)
            raise
        finally:
            with self._lock:
                self._pending = None

    def _check(self) -> Health | NotReady:
        engine, config = self.ctx.engine, self.ctx.config
        try:
            connection = (
                for_engine(engine).session_connection(engine, config)
                if self.dedicated
                else engine.connect()
            )
        except (EtlCraftError, SQLAlchemyError) as error:
            return self._refused(
                error,
                "could not open an Engine DB connection; check connectivity and database logs",
            )
        try:
            with connection:
                check_package_schema(self.ctx, connection=connection, package_only=True)
        except MigrationError as error:
            return self._refused(
                error,
                "package version does not match applied migrations; "
                "install the matching package and run `etl-craft migrate`",
            )
        except (EtlCraftError, SQLAlchemyError) as error:
            return self._refused(
                error,
                "could not check the Engine DB schema; check database logs and configuration",
            )
        return Health()

    @staticmethod
    def _refused(error: Exception, cause: str) -> NotReady:
        # Driver diagnostics can contain credentials, SQL, and private host names.
        message = f"Engine DB is not ready: {cause}"
        logger.error("Readiness check failed (%s): %s", type(error).__name__, message)
        return NotReady(message)


@contextmanager
def connection_process(ctx: OperationContext, role: ProcessRole) -> Iterator[OperationContext]:
    """Reserve process capacity until its requests and local children have stopped."""
    if not for_engine(ctx.engine).supports_api_replicas:
        yield ctx
        return
    if role == ProcessRole.RUN and (capacity := task_capacity(ctx.engine)) is not None:
        yield replace(ctx, child=replace(ctx.child, cancel=ctx.child.cancel or capacity[1]))
        return
    from etl_craft.engine.connection_budget import footprint

    budget = footprint(ctx.config, role)
    cancel = ctx.child.cancel or threading.Event()
    updated = replace(ctx, shutdown=ctx.shutdown or cancel, child=replace(ctx.child, cancel=cancel))
    with (
        acting_as(ctx.actor),
        reserve_process(
            ctx.engine,
            ctx.config,
            Allocation(role, budget, cancel, 60 + ctx.config.limits.engine_db_outage_seconds),
        ),
    ):
        yield updated
