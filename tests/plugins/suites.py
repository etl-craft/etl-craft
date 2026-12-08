"""Require every collected test to carry a registered suite marker from pyproject.toml.

Collection stops with a usage error that lists any unmarked tests so no test is silently
omitted from pull-request CI or cloud acceptance suites.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

PYPROJECT_FILE = Path(__file__).resolve().parents[2] / "pyproject.toml"


def suite_markers(path: Path = PYPROJECT_FILE) -> frozenset[str]:
    """Return the markers registered under ``[tool.pytest.ini_options].markers``."""
    with path.open("rb") as handle:
        lines = tomllib.load(handle)["tool"]["pytest"]["ini_options"]["markers"]
    return frozenset(str(line).split(":", 1)[0].strip() for line in lines)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    markers = suite_markers()
    unmarked = [
        item.nodeid
        for item in items
        if not any(mark.name in markers for mark in item.iter_markers())
    ]
    if unmarked:
        raise pytest.UsageError(
            "every test needs a registered suite marker from pyproject.toml; "
            "unmarked: " + ", ".join(unmarked)
        )
