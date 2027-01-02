"""Resolve configured source objects to the identities the warehouse dialect uses."""

from collections import defaultdict
from collections.abc import Iterator

from sqlalchemy.engine import Connection

from etl_craft.core.errors import MigrationError
from etl_craft.core.text import is_safe_identifier
from etl_craft.engine.queries import statement
from etl_craft.engine.repository.normalization import ObjectIdentity, object_identity


def resolve_source_identity(
    catalog_name: str | None,
    schema_name: str,
    table_name: str,
    catalog: str | None,
    dialect: str | None,
) -> ObjectIdentity:
    """Resolve the unquoted identifier components supported by source consumers."""
    parts = [part for part in (catalog_name, schema_name, table_name) if part is not None]
    if not all(is_safe_identifier(part) for part in parts):
        raise ValueError(f"source components {parts!r}: expected separate unquoted SQL identifiers")
    return object_identity(".".join(parts), catalog, dialect)


def _stored_identities(
    conn: Connection, catalog: str | None, dialect: str | None
) -> list[tuple[int, ObjectIdentity, ObjectIdentity]]:
    """Each table row's id, stored name and resolved name; two rows for one table are refused."""
    rows = []
    seen: dict[ObjectIdentity, list[int]] = defaultdict(list)
    for row in conn.execute(statement(conn, "source_contract_select_cfg_tables")):
        stored = (row.catalog_name, row.schema_name, row.table_name)
        try:
            identity = resolve_source_identity(*stored, catalog, dialect)
        except ValueError as error:
            raise MigrationError(f"CFG_TABLES TABLE_ID={row.table_id}: {error}") from error
        seen[identity].append(row.table_id)
        rows.append((row.table_id, stored, identity))
    duplicates = [
        f"{'.'.join(part for part in identity if part)} (TABLE_ID {', '.join(map(str, ids))})"
        for identity, ids in seen.items()
        if len(ids) > 1
    ]
    if duplicates:
        raise MigrationError(
            f"CFG_TABLES lists the same warehouse table more than once: {'; '.join(duplicates)}; "
            "expected one row per table, with or without its catalog, inactive rows included; "
            "point the tasks, rules and columns at one row and delete the other"
        )
    return rows


def resolve_project_sources(
    conn: Connection, catalog: str | None, dialect: str | None
) -> list[tuple[ObjectIdentity, ObjectIdentity]]:
    """Resolve current source identities once before committing a project migration."""
    changes = []
    for table_id, stored, identity in _stored_identities(conn, catalog, dialect):
        if identity == stored:
            continue
        changes.append((stored, identity))
        conn.execute(
            statement(conn, "source_contract_update_cfg_tables"),
            dict(zip(("catalog", "schema", "table"), identity, strict=True)) | {"id": table_id},
        )
    return changes


def table_problems(conn: Connection, catalog: str | None, dialect: str | None) -> Iterator[str]:
    """Yield what is wrong with the stored table rows, for ``validate`` and re-parses."""
    for row in conn.execute(statement(conn, "inactive_table_columns")):
        yield (
            f"COLUMN_ID={row.column_id} is active under inactive "
            f"TABLE_ID={row.table_id}; retire its columns or reactivate the table"
        )
    try:
        _stored_identities(conn, catalog, dialect)
    except MigrationError as error:
        yield str(error)
