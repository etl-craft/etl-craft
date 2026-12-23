"""Catalog comparison and gap-reporting enums split from ``core.enums``."""

from __future__ import annotations

from enum import StrEnum


class WarehouseFindingKind(StrEnum):
    """Why a table's warehouse comparison recorded a finding."""

    UNAVAILABLE = "UNAVAILABLE"
    NOT_DEPLOYED = "NOT_DEPLOYED"
    SCHEMA_DRIFT = "SCHEMA_DRIFT"


class GapState(StrEnum):
    """Comparison outcomes displayed in project documentation."""

    DEPLOYED_ONLY = "Deployed only"
    CONFIG_ONLY = "Config only"
    TYPE_MISMATCH = "Type mismatch"
    NULLABILITY_MISMATCH = "Nullability mismatch"
    KIND_MISMATCH = "Object kind mismatch"
    LINEAGE_GAP = "Lineage gap"
    MATCH = "Matched"
    UNCHECKED = "Unchecked"
    UNAVAILABLE = "Unavailable"
    STALE = "Stale"
    NOT_DECLARED = "Not declared"
    EXPECTED = "Expected before first deployment"


class GapAttribute(StrEnum):
    """Attributes with independent schema or lineage coverage."""

    OBJECT = "object"
    KIND = "object kind"
    COLUMN = "column"
    TYPE = "type"
    NULLABILITY = "nullability"
    LINEAGE = "lineage"
