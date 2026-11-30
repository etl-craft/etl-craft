"""What the catalog reads of a live table: its DDL, comments and grants.

``WarehouseDialect`` inherits these defaults; each warehouse overrides what it keeps elsewhere.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection


class LiveReads:
    """Defaults that read information_schema and the standard SHOW CREATE statements."""

    def live_definition(self, conn: Connection, target: str, kind: str | None) -> str:
        """Return the warehouse's own DDL for an existing ``catalog.schema.name``."""
        keyword = "VIEW" if kind == "VIEW" else "TABLE"
        return str(conn.execute(text(f"SHOW CREATE {keyword} {target}")).scalar_one())

    def live_grants(self, conn: Connection, target: str) -> tuple[str, ...] | None:
        """Return ``target``'s grants, one GRANT per grantee; None where the warehouse has none."""
        catalog, schema, name = target.split(".")
        rows = conn.execute(
            text(
                "SELECT * FROM information_schema.table_privileges WHERE "
                "lower(table_catalog) = lower(:c) AND lower(table_schema) = lower(:s) "
                "AND lower(table_name) = lower(:t)"
            ),
            {"c": catalog, "s": schema, "t": name},
        ).mappings()
        held: dict[str, set[str]] = {}
        for row in rows:
            values = {str(k).lower(): v for k, v in row.items()}
            held.setdefault(str(values["grantee"]), set()).add(str(values["privilege_type"]))
        return tuple(
            self.grant_statement(", ".join(sorted(held[grantee])), target, grantee)
            for grantee in sorted(held)
        )

    def grant_statement(self, privilege: str, target: str, grantee: str) -> str:
        """Render one privilege on ``target`` as this warehouse writes the GRANT."""
        return f"GRANT {privilege} ON TABLE {target} TO {grantee};"

    def table_comment(self, conn: Connection, target: str) -> str | None:
        """Return the comment information_schema.tables holds for ``target``, where it has one."""
        catalog, schema, name = target.split(".")
        row = (
            conn.execute(
                text(
                    "SELECT * FROM information_schema.tables WHERE "
                    "lower(table_catalog) = lower(:c) AND lower(table_schema) = lower(:s) "
                    "AND lower(table_name) = lower(:t)"
                ),
                {"c": catalog, "s": schema, "t": name},
            )
            .mappings()
            .first()
        )
        values = {str(key).lower(): value for key, value in (row or {}).items()}
        found = [values[k] for k in ("comment", "table_comment", "remarks") if values.get(k)]
        return str(found[0]) if found else None

    def column_comments(self, conn: Connection, target: str) -> dict[str, str]:
        """Return column comments information_schema.columns does not carry; it does by default."""
        return {}
