"""Any other database, through standard SQL and its own SQLAlchemy dialect."""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from functools import cached_property
from typing import TYPE_CHECKING, Any, Self
from uuid import uuid4

from sqlalchemy import Cast, String, Text, inspect, literal_column, text
from sqlalchemy.engine import Connection, Dialect, Engine, make_url
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.types import TypeEngine

from etl_craft.config.auth import warehouse_by_key
from etl_craft.core.text import as_subquery
from etl_craft.dialects.warehouse.base import AUDIT_COLUMN_TYPES, WarehouseDialect
from etl_craft.dialects.warehouse.metadata import TableMetadata
from etl_craft.dialects.warehouse.standard_rules import VALUE

if TYPE_CHECKING:
    from sqlalchemy.engine.interfaces import DBAPIConnection

    from etl_craft.config import CloningConfig

CHECK_TABLE = "etl_check"
CHECK_SECONDS = 3600
"""A check table this old belongs to a process that died before dropping it."""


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

    def __init__(self, driver: str = "") -> None:
        """Take the SQLAlchemy dialect's name, which ``as_text`` and ``text_storage`` need."""
        self.driver = driver

    def bound(self, driver: str) -> Self:
        """Return the dialect for one SQLAlchemy dialect, which knows the names of types."""
        return type(self)(driver)

    @cached_property
    def _driver(self) -> Dialect:
        return make_url(f"{self.driver}://").get_dialect()()

    def text_storage(self) -> str:
        """Take SQLAlchemy's name for unlimited text: the standard's CLOB is rarely spelled so."""
        return str(Text().compile(dialect=self._driver))

    def as_text(self, expression: str) -> str:
        """Cast through SQLAlchemy, which knows the type a CAST to text names here."""
        return _cast(Text(), self._driver).replace(VALUE, expression)

    def limit(self, rows: int) -> str:
        """Leave it to the caller: the standard's FETCH FIRST is missing on MySQL."""
        return ""

    def typed_text(self, expression: str) -> str:
        """Leave generated text as it is: the work table it goes into has the type."""
        return "CASE WHEN 1 = 0 THEN '' END" if expression == "NULL" else expression

    def text_columns(self, conn: Connection, table: str) -> frozenset[str]:
        """Return the text columns: a cast could lose the collation that tells keys apart."""
        types = self._types(conn, table)
        return frozenset(name for name, kind in types.items() if isinstance(kind, String))

    def column_casts(self, conn: Connection, table: str) -> dict[str, str]:
        """Return each column's CAST to its own type, with ``VALUE`` where the value goes."""
        return {name: _cast(kind, conn.dialect) for name, kind in self._types(conn, table).items()}

    def bound_match(self, conn: Connection, table: str, column: str, parameter: str) -> str:
        """Cast the parameter to any type but text, whose collation a cast could lose."""
        kind = self._types(conn, table)[column.lower()]
        value = parameter if isinstance(kind, String) else _cast(kind, conn.dialect)
        return f"{column} = {value.replace(VALUE, parameter)}"

    def _types(self, conn: Connection, table: str) -> dict[str, TypeEngine[object]]:
        relation = self._found(conn, table)
        if relation is None:
            return {}
        schema, name, _ = relation
        columns = inspect(conn).get_columns(name, schema=schema)
        return {str(column["name"]).lower(): column["type"] for column in columns}

    def full_column_types(self, conn: Connection, table: str) -> dict[str, str]:
        """Read the column types through SQLAlchemy."""
        return {
            name: kind.compile(dialect=conn.dialect)
            for name, kind in self._types(conn, table).items()
        }

    def supports_insert_merge(self, conn: Connection) -> bool:
        """MERGE is optional in the standard, and several databases have none."""
        return False

    def event_probe_sql(self, sql: str, max_rows: int) -> str:
        """Wrap the query; the caller reads only as many rows as it needs."""
        return f"SELECT * FROM {as_subquery(sql)} etl_craft_event"

    def script_autocommit(self, engine: Engine, driver: DBAPIConnection) -> None:
        """Change nothing: the script commits after each statement instead."""
        return None

    def relation(self, name: str) -> str:
        """Name a table by schema only: not every database has a catalog above it."""
        return ".".join(name.split(".")[-2:])

    def audit_column_type(self, column: str) -> str:
        """Plain UTC timestamps, and a length on every text column, as the standard requires."""
        if column == "EC_PROTECTION":
            return self.text_storage()
        kind = AUDIT_COLUMN_TYPES[column]
        return "TIMESTAMP(6)" if kind.startswith("TIMESTAMP") else kind

    def declared_table_ddl(self, target: str, columns: str, params: Mapping[str, str]) -> str:
        """Create an empty table from declared ``columns``, EC_ROW_ID among them."""
        return f"CREATE TABLE {self.relation(target)} ({columns})"

    def cloning_storage_problem(self, cloning: CloningConfig) -> str | None:
        """Refuse cloning, whose mirrors need more than standard SQL."""
        return (
            "Cloning is not available on a generic warehouse: standard SQL has no form for its "
            "mirrors; remove Cloning from craft-connector.yml, or query the Engine DB itself"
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
        table = check_table(schema)
        with engine.connect() as conn:
            self._drop_old_checks(conn, schema, int(time.time()))
            conn.execute(text(f"CREATE TABLE {table} (K VARCHAR(10), N INTEGER)"))
            conn.commit()
            try:
                return _problem(conn, table)
            finally:
                conn.rollback()
                conn.execute(text(f"DROP TABLE {table}"))
                conn.commit()

    def _drop_old_checks(self, conn: Connection, schema: str, now: int) -> None:
        """Drop the check tables of processes that died before they could."""
        inspector = inspect(conn)
        schemas = [s.rsplit(".", 1)[-1].strip('"') for s in inspector.get_schema_names()]
        for name in inspector.get_table_names(schema=_spelled(schema, schemas) or schema):
            prefix, _, rest = name.lower().partition(f"{CHECK_TABLE}_")
            written = rest.partition("_")[0]
            if prefix or not written.isdigit() or now - int(written) < CHECK_SECONDS:
                continue
            try:
                self.drop_scratch(conn, f"{schema}.{name}")
            except SQLAlchemyError:
                conn.rollback()
                # Another process may have dropped it first; anything else is a real failure.
                if self._found(conn, f"{schema}.{name}") is not None:
                    raise


def check_table(schema: str) -> str:
    """Name a table for a check; the next ``unsuitable`` drops one its process left behind."""
    return f"{schema}.{CHECK_TABLE}_{int(time.time())}_{uuid4().hex[:6]}"


def _spelled(name: str, names: Sequence[str]) -> str | None:
    """Find ``name`` as written, else in the case the database keeps unquoted names in."""
    if name in names:
        return name
    return next((found for found in names if found.lower() == name.lower()), None)


def _cast(kind: TypeEngine[Any], driver: Dialect) -> str:
    """Render a CAST; a column's own collation stays with the column, as no CAST can name it."""
    if isinstance(kind, String):
        kind = kind.adapt(type(kind), collation=None)
    return str(Cast(literal_column(VALUE), kind).compile(dialect=driver))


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
