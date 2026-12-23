"""Catalog comparison enums split from ``core.enums``."""

from __future__ import annotations

from enum import StrEnum


class WarehouseFindingKind(StrEnum):
    """Why a table's warehouse comparison recorded a finding."""

    UNAVAILABLE = "UNAVAILABLE"
    NOT_DEPLOYED = "NOT_DEPLOYED"
    SCHEMA_DRIFT = "SCHEMA_DRIFT"
