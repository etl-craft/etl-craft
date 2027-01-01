"""How a dialect names, finds and drops relations; each default suits a supported warehouse."""

from __future__ import annotations

from typing import Self

from sqlalchemy import text
from sqlalchemy.engine import Connection, Engine


class Relations:
    """Relation names and existence, and whether the database can be a warehouse at all."""

    def schema_exists(self, conn: Connection, catalog: str, schema: str) -> bool:
        """Whether ``schema`` exists in ``catalog``."""
        found = conn.execute(
            text(
                "SELECT 1 FROM information_schema.schemata WHERE lower(catalog_name) = "
                "lower(:catalog) AND lower(schema_name) = lower(:schema)"
            ),
            {"catalog": catalog, "schema": schema},
        ).first()
        return found is not None

    standard_sql = False
    """Whether only standard SQL may be sent: no MERGE, no replacing DDL, no stored hashes."""

    string_type: str = "VARCHAR"
    """The type values are cast to before hashing."""

    def bound(self, driver: str) -> Self:
        """Return the dialect for connections through the SQLAlchemy dialect ``driver``."""
        return self

    def text_storage(self) -> str:
        """Return the type of a column that holds any value as text."""
        return self.string_type

    def as_text(self, expression: str) -> str:
        """Render a value as text."""
        return f"CAST({expression} AS {self.string_type})"

    def typed_text(self, expression: str) -> str:
        """Give a generated text expression, or ``NULL``, the text type."""
        return f"CAST({expression} AS {self.string_type})"

    def limit(self, rows: int) -> str:
        """Return the clause that stops a query after ``rows`` rows; the caller reads no more."""
        return f" LIMIT {rows}"

    def text_columns(self, conn: Connection, table: str) -> frozenset[str]:
        """Return the columns to compare as they are, because casting them could change a key."""
        return frozenset()

    def relation(self, name: str) -> str:
        """Return how SQL names the table whose full name is ``catalog.schema.table``."""
        return name

    def relation_kinds(self, conn: Connection, names: tuple[str, ...]) -> dict[int, str] | None:
        """Return each existing relation's type by position, or None to query the catalog."""
        return None

    def drop_scratch(self, conn: Connection, name: str) -> None:
        """Drop a scratch table if it exists."""
        conn.execute(text(f"DROP TABLE IF EXISTS {name}"))

    def unsuitable(self, engine: Engine, schema: str) -> str | None:
        """Return why this database cannot be a warehouse, or None; supported ones always can."""
        return None
