"""A task's time limit."""

from __future__ import annotations

from collections.abc import Mapping

from etl_craft.config import ConnectorConfig
from etl_craft.core.errors import HandlerError
from etl_craft.core.task_parameters import read_int


def task_timeout_seconds(
    params: Mapping[str, str], config: ConnectorConfig, *, task: str = ""
) -> int:
    """Return a task's time limit in seconds; 0 means none.

    The task's ``TASK_TIMEOUT_SECONDS`` parameter wins over ``Orchestration.Task_timeout_seconds``.
    Raises ``HandlerError`` for a parameter that is not a whole number of seconds.
    """
    return read_int(
        params,
        "TASK_TIMEOUT_SECONDS",
        task=task,
        default=config.limits.task_timeout_seconds,
        error_type=HandlerError,
    )
