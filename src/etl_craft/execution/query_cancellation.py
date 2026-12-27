"""Physical process exit and independently confirmed warehouse query endings."""

import logging
from collections.abc import Callable
from functools import partial

from etl_craft.config import ConnectorConfig
from etl_craft.core.errors import EtlCraftError, LockTimeoutError
from etl_craft.warehouse.connection import warehouse_dialect
from etl_craft.warehouse.fencing import confirm_stopped
from etl_craft.warehouse.questions import Question, ask

logger = logging.getLogger(__name__)


def confirm(
    config: ConnectorConfig, tag: str, *, observed: Callable[[], None] | None = None
) -> str | None:
    """Return an actionable pending reason, never an acknowledgement guessed from process exit."""
    if config.warehouse is None or warehouse_dialect(config).process_local_queries:
        logger.info("%s: embedded warehouse query ended with its process", tag)
        return None
    if not warehouse_dialect(config).session_fencing:
        reason = (
            f"{tag}: only the process stopped; {warehouse_dialect(config).spec.display_name} "
            "has no query cancellation adapter; expected confirmed warehouse query endings; "
            "stop its queries in the warehouse before retrying"
        )
        logger.error("%s", reason)
        return reason
    try:
        confirm_stopped(config, tag, observed=observed)
    except EtlCraftError as error:
        reason = f"{tag}: warehouse cancellation remains pending: {error}"
        logger.error("%s", reason)
        return reason
    logger.info("%s: warehouse queries confirmed stopped", tag)
    return None


def ask_confirmation(
    config: ConnectorConfig, tag: str, *, observed: Callable[[], None] | None = None
) -> Question[str | None]:
    """Confirm in a thread of its own, for a caller that serves other tasks meanwhile."""
    return ask(("stop", tag), tag, partial(confirm, config, tag, observed=observed))


def pending_reason(question: Question[str | None]) -> str | None:
    """Return its answer; one that does not come in time is a reason too."""
    try:
        return question.result()
    except LockTimeoutError as error:
        return str(error)


def confirm_promptly(config: ConnectorConfig, tag: str) -> str | None:
    """Confirm for a caller that others wait for: it goes on without a late answer."""
    return pending_reason(ask_confirmation(config, tag))
