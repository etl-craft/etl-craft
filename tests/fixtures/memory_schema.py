"""The SQLite Engine DB schema in memory, for reading its tables and checking statements."""

import re
import sqlite3
from pathlib import Path

SCHEMA = Path(__file__).parents[2] / "src/etl_craft/dialects/engine/sqlite/schema.sql"


def created_schema() -> sqlite3.Connection:
    """Create the SQLite schema in memory and return its connection."""
    text = SCHEMA.read_text(encoding="utf-8")
    conn = sqlite3.connect(":memory:")
    for name in set(re.findall(r"\b(etl_craft_\w+)\(", text)):
        conn.create_function(name, -1, lambda *_: "x")
    conn.executescript(text)
    return conn
