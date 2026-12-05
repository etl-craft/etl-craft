"""Read source credentials from the process environment without embedding them in metadata."""

import os

from etl_craft.scripting import ScriptResult


def run(task):
    """Set SOURCE_PASSWORD where this script runs."""
    password = os.environ["SOURCE_PASSWORD"]
    task.logger.info("source credential is configured: %s", bool(password))
    return ScriptResult(0)
