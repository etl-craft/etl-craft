"""Snowflake warehouse, Iceberg tables."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import TYPE_CHECKING, ClassVar

from sqlalchemy import text
from sqlalchemy.engine import Connection

from etl_craft.config.auth import warehouse_by_key
from etl_craft.core.errors import ConfigurationError, SqlGuardError
from etl_craft.core.text import is_safe_identifier
from etl_craft.dialects.warehouse.base import ReplaceStrategy
from etl_craft.dialects.warehouse.metadata import unbounded_varchar
from etl_craft.dialects.warehouse.snowflake import SnowflakeWarehouse

if TYPE_CHECKING:
    from etl_craft.config import CloningConfig

SNOWFLAKE_MANAGED_VOLUME = "SNOWFLAKE_MANAGED"
"""The external volume that means Snowflake's own managed storage."""

SNOWFLAKE_CATALOG = "SNOWFLAKE"
"""The catalog that means Snowflake manages the Iceberg metadata itself."""


class SnowflakeIcebergWarehouse(SnowflakeWarehouse):
    """Snowflake, Iceberg tables: on Snowflake-managed storage unless a volume is named.

    A task names its storage with the ``EXTERNAL_VOLUME`` and ``BASE_LOCATION`` parameters,
    since a team may point different targets at different volumes; cloning mirrors use the
    Cloning section's ``External_volume`` and ``Base_location``. A task's ``CATALOG`` parameter
    names a catalog integration for a table in an externally managed Iceberg catalog; the
    default is Snowflake's own catalog. Whether Snowflake accepts writes to an external catalog
    depends on the integration.
    """

    spec = warehouse_by_key("snowflake_iceberg")
    replace_strategy: ReplaceStrategy = "copy_and_restore"
    storage_parameters = frozenset({"EXTERNAL_VOLUME", "BASE_LOCATION", "CATALOG"})

    def preserve_replacement_properties(
        self, conn: Connection, target: str, candidate: str
    ) -> None:
        """Carry table comments; refuse customer storage and clustering before promotion."""
        ddl = str(
            conn.execute(text("SELECT GET_DDL('TABLE', :target)"), {"target": target}).scalar_one()
        )
        volume = re.search(r"EXTERNAL_VOLUME\s*=\s*'([^']*)'", ddl, re.IGNORECASE)
        if (volume and volume[1] != SNOWFLAKE_MANAGED_VOLUME) or re.search(
            r"CLUSTER BY|NOT NULL|PRIMARY KEY|UNIQUE|COMMENT\s+'", ddl, re.IGNORECASE
        ):
            raise SqlGuardError(
                f"{target}: CTAS cannot preserve storage, clustering or column metadata; "
                "use OVERWRITE_TABLE"
            )
        catalog, schema, table = target.split(".")
        query = text(
            f"SELECT comment FROM {catalog}.information_schema.tables "
            "WHERE lower(table_schema) = lower(:schema) AND lower(table_name) = lower(:table)"
        )
        comment = conn.execute(query, {"schema": schema, "table": table}).scalar_one()
        if comment is not None:
            conn.execute(
                text(f"ALTER ICEBERG TABLE {candidate} SET COMMENT = :comment"),
                {"comment": comment},
            )
        actual = conn.execute(
            query, {"schema": schema, "table": candidate.split(".")[-1]}
        ).scalar_one()
        if actual != comment:
            raise SqlGuardError(f"{target}: replacement comment did not match; use OVERWRITE_TABLE")

    def backup_table(self, conn: Connection, backup: str, target: str) -> None:
        """Keep recovery rows in a native table, independent of an Iceberg base location."""
        conn.execute(text(f"CREATE TABLE {backup} AS SELECT * FROM {target}"))

    def create_table_as(
        self, conn: Connection, qualified_name: str, select_sql: str, params: Mapping[str, str]
    ) -> None:
        """Run CREATE ICEBERG TABLE, format version 2, on the task's volume or Snowflake's."""
        conn.execute(
            text(f"CREATE ICEBERG TABLE {qualified_name} {self._storage(params)}AS {select_sql}")
        )

    def declared_table_ddl(self, target: str, columns: str, params: Mapping[str, str]) -> str:
        """Declare an Iceberg table on the task's volume, as CREATE ... AS SELECT does.

        Snowflake's Iceberg tables keep no VARCHAR bound, so declared bounds are dropped.
        """
        declared = unbounded_varchar(columns)
        return f"CREATE ICEBERG TABLE {target} ({declared}) {self._storage(params)}".rstrip()

    def _storage(self, params: Mapping[str, str]) -> str:
        """Return the volume, version, catalog and base location clauses, checked."""
        problem = self.task_storage_problem(params)
        if problem:
            raise SqlGuardError(problem)
        external_volume = _task_volume(params)
        catalog = _task_catalog(params)
        base_location = (params.get("BASE_LOCATION") or "").strip()
        for value, name in ((external_volume, "EXTERNAL_VOLUME"), (base_location, "BASE_LOCATION")):
            if "'" in value:
                raise SqlGuardError(
                    f"CFG_TASK_PARAMETERS.{name} must not contain a quote: {value!r}"
                )
        location_clause = (
            f"BASE_LOCATION = '{base_location}' "
            if external_volume != SNOWFLAKE_MANAGED_VOLUME
            else ""
        )
        return (
            f"EXTERNAL_VOLUME = '{external_volume}' "
            "ICEBERG_VERSION = 2 "
            f"CATALOG = '{catalog}' "
            f"{location_clause}"
        )

    def task_storage_problem(self, params: Mapping[str, str]) -> str | None:
        """Check the task's storage parameters fit together.

        A customer ``EXTERNAL_VOLUME`` needs ``BASE_LOCATION``; Snowflake-managed storage needs
        neither. A ``CATALOG`` other than Snowflake's is a plain identifier and needs a
        customer volume, because an external catalog's data never lives in managed storage.
        """
        volume = _task_volume(params)
        catalog = _task_catalog(params)
        if catalog != SNOWFLAKE_CATALOG:
            if not is_safe_identifier(catalog):
                return (
                    f"CFG_TASK_PARAMETERS.CATALOG={catalog!r} must name a Snowflake catalog "
                    "integration, a plain identifier"
                )
            if volume == SNOWFLAKE_MANAGED_VOLUME:
                return (
                    f"an Iceberg table in the external catalog {catalog!r} needs an "
                    "EXTERNAL_VOLUME: Snowflake-managed storage is only for Snowflake's own "
                    "catalog"
                )
        if volume != SNOWFLAKE_MANAGED_VOLUME and not (params.get("BASE_LOCATION") or "").strip():
            return (
                f"an Iceberg table on Snowflake with a customer EXTERNAL_VOLUME ({volume!r}) "
                "needs BASE_LOCATION, the path within that volume — add it as a "
                "CFG_TASK_PARAMETERS value, or drop EXTERNAL_VOLUME to use Snowflake-managed "
                "storage"
            )
        return None

    def mirror_table_ddl(self, name: str, column_ddl: str, cloning: CloningConfig) -> str | None:
        """Mirror into an Iceberg table, on Snowflake's storage unless Cloning names a volume."""
        problem = self.cloning_storage_problem(cloning)
        if problem:
            raise ConfigurationError(problem)
        base = cloning.base_location
        storage = self._storage(
            {
                "EXTERNAL_VOLUME": cloning.external_volume,
                "BASE_LOCATION": f"{base}/{name}" if base else "",
            }
        )
        return f"CREATE ICEBERG TABLE {name} ({column_ddl}) {storage}".rstrip()

    def cloning_storage_problem(self, cloning: CloningConfig) -> str | None:
        """Refuse one of ``External_volume`` and ``Base_location`` alone, or a quote in either."""
        volume, base = cloning.external_volume, cloning.base_location
        if (volume in {"", SNOWFLAKE_MANAGED_VOLUME}) == bool(base):
            return (
                f"Cloning External_volume={volume!r} and Base_location={base!r}: expected both, "
                "for copies on a volume of your own, or neither, for Snowflake-managed storage; "
                "correct them in craft-connector.yml"
            )
        for value, label in ((volume, "External_volume"), (base, "Base_location")):
            if "'" in value:
                return f"Cloning {label} must not contain a quote: {value!r}"
        return None

    def alter_table_keyword(self) -> str:
        """Return ALTER ICEBERG TABLE: Snowflake refuses plain ALTER TABLE on an Iceberg table."""
        return "ALTER ICEBERG TABLE"

    stored_types: ClassVar[Mapping[str, str]] = {"TIMESTAMP(6) WITH TIME ZONE": "TIMESTAMP_LTZ(6)"}
    """Iceberg keeps a zoned timestamp as an instant, which Snowflake names TIMESTAMP_LTZ."""

    def evolution_column_type(self, data_type: str) -> str:
        """Iceberg strings have no bounds; native stages can report different VARCHAR limits."""
        return unbounded_varchar(super().evolution_column_type(data_type))

    def audit_column_type(self, column: str) -> str:
        """Use TIMESTAMP_NTZ(6) for audit instants: an Iceberg table refuses TIMESTAMP_TZ.

        The engine writes only UTC instants, so storing them without a zone loses nothing.
        """
        if column in {"EC_CREATED_AT", "EC_UPDATED_AT"}:
            return "TIMESTAMP_NTZ(6)"
        return super().audit_column_type(column)


def _task_volume(params: Mapping[str, str]) -> str:
    return (params.get("EXTERNAL_VOLUME") or "").strip() or SNOWFLAKE_MANAGED_VOLUME


def _task_catalog(params: Mapping[str, str]) -> str:
    return (params.get("CATALOG") or "").strip() or SNOWFLAKE_CATALOG
