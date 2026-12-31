"""Connection tests run before a pipeline run starts.

``run --pipeline-code``, ``run --init-only`` and the controller test the connections a run will use
before they start or resume it. A warehouse failure stops the run before any task starts. That is
the warehouse, when a task's handler is ``SQL`` or ``BUSINESS_RULES`` or cloning is on, and with
cloning on, that the warehouse profile's ``schema``, where cloning writes, exists. Alerts are
separate runs that record their own delivery failures; ``doctor`` tests the email relay.

The Engine DB needs no test of its own: finding the pipeline already used it. ``PYTHON`` scripts
connect by themselves, so they add nothing. A single-writer warehouse (a DuckDB file) is not
tested: there is no server to be down, and a running task may hold its one writer's lock.
"""

from __future__ import annotations

import logging
import smtplib
from collections.abc import Generator
from concurrent.futures import wait

from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError

from etl_craft.config import ConnectorConfig
from etl_craft.core.enums import EmailTransport, Handler, TlsMode
from etl_craft.core.errors import ConnectionTestError, EtlCraftError
from etl_craft.core.redaction import mask_text
from etl_craft.handlers.mail import open_smtp, sendmail_problem, tls_context
from etl_craft.handlers.resources import LocalLocker
from etl_craft.warehouse.connection import (
    READ_ONLY_WAIT_SECONDS,
    is_single_writer,
    open_warehouse,
    warehouse_dialect,
    warehouse_schema_problem,
    warehouse_target_label,
)
from etl_craft.warehouse.questions import ANSWER_SECONDS, LOST_SECONDS, ask

logger = logging.getLogger(__name__)

SMTP_TEST_TIMEOUT_SECONDS = 10.0
"""How long the email relay test waits for the relay."""

PROMPT_SECONDS = 0.5
"""How long a supervisor waits for an answer before it goes on with its other runs."""

WAREHOUSE_HANDLERS = frozenset({Handler.SQL, Handler.BUSINESS_RULES})
"""The handlers whose tasks the engine runs against the warehouse."""


def probe_warehouse(
    config: ConnectorConfig, engine_db: Engine | None = None, *, schema: bool = False
) -> str | None:
    """Open the warehouse as a task does and run ``SELECT 1``; return the problem, or ``None``.

    With ``schema``, the profile's schema must exist too.
    """
    try:
        with open_warehouse(
            config,
            None if engine_db is None else LocalLocker(engine_db, config),
            wait_seconds=READ_ONLY_WAIT_SECONDS,
            standard_sql=True,
        ) as warehouse:
            with warehouse.connect() as conn:
                conn.execute(text("SELECT 1"))
            if not schema:
                return None
            assert config.warehouse is not None
            return warehouse_schema_problem(config, warehouse) or warehouse_dialect(
                config
            ).unsuitable(warehouse, config.warehouse.schema)
    except (EtlCraftError, SQLAlchemyError, OSError) as error:
        label = warehouse_target_label(config) if config.warehouse is not None else "warehouse"
        return f"{label}: {mask_text(str(error))}"


def probe_email_relay(config: ConnectorConfig) -> str | None:
    """Reach the email relay using its TLS mode and send ``NOOP``, or check sendmail.

    Returns the problem, or ``None``. It does not log in, so the test never spends an attempt
    against a relay that locks accounts out.
    """
    if config.email is None:
        return None
    profile = config.email
    if profile.transport == EmailTransport.SENDMAIL:
        return sendmail_problem(profile)
    try:
        with open_smtp(profile, timeout=SMTP_TEST_TIMEOUT_SECONDS) as relay:
            if profile.tls_mode == TlsMode.STARTTLS:
                relay.starttls(context=tls_context(profile))
            relay.noop()
    except (smtplib.SMTPException, OSError, EtlCraftError, ValueError) as error:
        return f"{profile.host}:{profile.port}: {error}"
    return None


def connection_steps(
    engine: Engine,
    config: ConnectorConfig,
    pipeline_code: str,
    handlers: set[str],
    *,
    starts_tasks: bool = True,
) -> Generator[float, None, None]:
    """Test each connection a run of the pipeline uses; ``ConnectionTestError`` names failures.

    A stopped warehouse can need minutes to start, so whoever starts the run's tasks waits for as
    long as an answer can come, and a controller advances its other runs meanwhile. Whoever only
    admits the run (``starts_tasks`` off) goes on after ``ANSWER_SECONDS``.
    """
    uses_warehouse = bool(handlers & WAREHOUSE_HANDLERS) or config.cloning.enabled
    if config.warehouse is None or not uses_warehouse or is_single_writer(config):
        return
    schema = config.cloning.enabled
    test = ask(
        ("connection test", repr(config.warehouse), schema),
        warehouse_target_label(config),
        lambda: probe_warehouse(config, engine, schema=schema),
    )
    wait([test.answer], timeout=max(0.0, PROMPT_SECONDS - test.waited()))
    told = False
    while not test.answer.done():
        if not told and test.waited() >= ANSWER_SECONDS:
            told = True
            logger.warning(
                "%s: %s has not answered the connection test for %d s; the run's tasks start "
                "once it does",
                pipeline_code,
                test.about,
                test.waited(),
            )
            if not starts_tasks:
                return
        if test.waited() >= LOST_SECONDS:
            raise _failed(
                pipeline_code,
                f"{test.about} has not answered within {LOST_SECONDS} s; check the warehouse "
                "server",
            )
        yield 0.1
    problem = test.answer.result()
    if problem is not None:
        raise _failed(pipeline_code, problem)
    logger.debug("%s: connection tests passed", pipeline_code)


def _failed(pipeline_code: str, problem: str) -> ConnectionTestError:
    return ConnectionTestError(
        f"{pipeline_code}: a connection test failed, so no run was started — warehouse: {problem}"
    )
