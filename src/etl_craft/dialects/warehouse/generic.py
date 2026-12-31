"""Any other database, through standard SQL and its own SQLAlchemy dialect."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError

from etl_craft.config.auth import warehouse_by_key
from etl_craft.dialects.warehouse.base import AUDIT_COLUMN_TYPES, WarehouseDialect
from etl_craft.dialects.warehouse.metadata import TableMetadata

if TYPE_CHECKING:
    from etl_craft.config import CloningConfig


class GenericWarehouse(WarehouseDialect):
    """A database with no dialect of its own.

    Nothing here depends on which database it is. What standard SQL leaves open is tried on a
    scratch table, and a database that would lose or change rows is refused.
    """

    spec = warehouse_by_key("generic")
    standard_sql = True
    temporary_tables = False
    catalog_columns = False
    metadata_types_complete = True

    def relation(self, name: str) -> str:
        """Name a table by schema only: not every database has a catalog above it."""
        return ".".join(name.split(".")[-2:])

    def audit_column_type(self, column: str) -> str:
        """Plain UTC timestamps, and a length on every text column, as the standard requires."""
        if column == "ETL_PROTECTION":
            return "VARCHAR(4000)"
        kind = AUDIT_COLUMN_TYPES[column]
        return "TIMESTAMP(6)" if kind.startswith("TIMESTAMP") else kind

    def declared_table_ddl(self, target: str, columns: str, params: Mapping[str, str]) -> str:
        """Create an empty table from declared ``columns``, ROW_ID among them."""
        return f"CREATE TABLE {self.relation(target)} ({columns})"

    def cloning_storage_problem(self, cloning: CloningConfig) -> str | None:
        """Refuse cloning, whose mirrors need more than standard SQL."""
        return (
            "Cloning is not available on a generic warehouse, which takes managed SQL tasks "
            "only; remove Cloning from craft-connector.yml, or query the Engine DB itself"
        )

    def add_column_sql(self, table: str, column: str, kind: str, *, target: bool) -> str:
        """Add one nullable column."""
        return f"ALTER TABLE {self.relation(table)} ADD COLUMN {column} {kind}"

    def view_ddl(
        self, qualified_name: str, select_sql: str, *, secure: bool, exists: bool = False
    ) -> str:
        """Create a view; one that exists is dropped first."""
        super().view_ddl(qualified_name, select_sql, secure=secure, exists=exists)
        return f"CREATE VIEW {self.relation(qualified_name)} AS {select_sql}"

    def relation_kinds(self, conn: Connection, names: tuple[str, ...]) -> dict[int, str]:
        """Read relation types through SQLAlchemy."""
        found = ((index, self._found(conn, name)) for index, name in enumerate(names))
        return {index: relation[2] for index, relation in found if relation is not None}

    def read_metadata(self, conn: Connection, table: str) -> TableMetadata:
        """Read column names, types and nullability through SQLAlchemy."""
        relation = self._found(conn, table)
        if relation is None:
            return TableMetadata(())
        schema, name, _ = relation
        return TableMetadata(
            tuple(
                (
                    str(column["name"]),
                    column["type"].compile(dialect=conn.dialect),
                    None,
                    None,
                    "YES" if column.get("nullable", True) else "NO",
                )
                for column in inspect(conn).get_columns(name, schema=schema)
            )
        )

    def drop_scratch(self, conn: Connection, name: str) -> None:
        """Look for the table first: DROP TABLE IF EXISTS is not standard SQL."""
        if self._found(conn, name) is not None:
            conn.execute(text(f"DROP TABLE {name}"))
            conn.commit()

    def _found(self, conn: Connection, name: str) -> tuple[str, str, str] | None:
        """Return the schema, name and type of a relation as the database spells them."""
        schema, table = name.split(".")[-2:]
        inspector = inspect(conn)
        schemas = [s.rsplit(".", 1)[-1].strip('"') for s in inspector.get_schema_names()]
        actual = _spelled(schema, schemas)
        if actual is None:
            return None
        for kind, names in (
            ("BASE TABLE", inspector.get_table_names(schema=actual)),
            ("VIEW", inspector.get_view_names(schema=actual)),
        ):
            if (found := _spelled(table, names)) is not None:
                return actual, found, kind
        return None

    def schema_exists(self, conn: Connection, catalog: str, schema: str) -> bool:
        """Look for the schema where SQLAlchemy lists them; some dialects prefix the catalog."""
        names = inspect(conn).get_schema_names()
        return schema.lower() in {name.rsplit(".", 1)[-1].strip('"').lower() for name in names}

    def unsuitable(self, engine: Engine, schema: str) -> str | None:
        """Try, on a scratch table, what a load relies on and standard SQL does not promise."""
        table = f"{schema}.etl_check_{uuid4().hex[:12]}"
        with engine.connect() as conn:
            conn.execute(text(f"CREATE TABLE {table} (K VARCHAR(10), N INTEGER)"))
            conn.commit()
            try:
                return _problem(conn, table)
            finally:
                conn.rollback()
                conn.execute(text(f"DROP TABLE {table}"))
                conn.commit()


def _spelled(name: str, names: Sequence[str]) -> str | None:
    """Find ``name`` as written, else in the case the database keeps unquoted names in."""
    if name in names:
        return name
    return next((found for found in names if found.lower() == name.lower()), None)


def _problem(conn: Connection, table: str) -> str | None:
    insert = text(f"INSERT INTO {table} (K) VALUES (:value)")
    count = text(f"SELECT COUNT(*) FROM {table}")
    conn.execute(insert, {"value": "a"})
    conn.rollback()
    if conn.execute(count).scalar_one():
        return (
            "a rolled-back INSERT stayed in the table, so a failed load would leave part of its "
            "rows; expected a database that undoes it. Use tables that support transactions"
        )
    conn.execute(insert, {"value": "a"})
    conn.commit()
    for other, said in (("A", "'a' and 'A'"), ("a ", "'a' and 'a ' (with a space after it)")):
        same = conn.execute(
            text(f"SELECT COUNT(*) FROM {table} WHERE K = :value"), {"value": other}
        ).scalar_one()
        if same:
            return (
                f"text columns treat {said} as equal, so rows with different keys would overwrite "
                "each other; expected them to differ. Give the schema a default collation that "
                "compares text exactly (on MySQL, utf8mb4_0900_bin)"
            )
    try:
        conn.execute(text(f"INSERT INTO {table} (N) SELECT K FROM {table}"))
    except DBAPIError:
        return None
    return (
        "the text 'a' went into an INTEGER column without an error, so bad values would be stored "
        "silently; expected the database to refuse it. Turn on its strict mode (on MySQL, "
        "STRICT_TRANS_TABLES in sql_mode)"
    )
