"""The deployment smoke scripts run only at a release; their SQL is checked on every change."""

import ast
from pathlib import Path

import pytest

from fixtures.memory_schema import created_schema

pytestmark = pytest.mark.unit

SCRIPTS = Path(__file__).parents[2] / "scripts" / "deployment"


class AnyValue(dict):
    """Bind NULL to every named parameter."""

    def __missing__(self, key):
        return None


def test_the_smoke_scripts_query_tables_and_columns_that_exist():
    queries = [
        node.value
        for path in sorted(SCRIPTS.glob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.startswith("SELECT ")
    ]
    assert queries
    conn = created_schema()
    for query in queries:
        conn.execute(f"EXPLAIN {query}", AnyValue())
