"""Construct environments for supervised task interpreters."""

import os


def child_environment(*, host: bool = False) -> dict[str, str]:
    """Local tasks share host trust and need Engine DB and privacy credentials."""
    return {
        key: value
        for key, value in os.environ.items()
        if (
            key not in {"ETL_CRAFT_TOKEN", "ETL_CRAFT_ATTEMPT_OWNER"}
            if host
            else not key.startswith("ETL_CRAFT_")
        )
    }
