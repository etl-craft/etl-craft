"""Configuration cloning."""

from __future__ import annotations

from pathlib import Path

from etl_craft.config.loader_helpers import (
    Profiled,
    parse_bool,
    profiled_settings,
    reject_unknown,
    whole_number,
)
from etl_craft.config.model import CloningConfig
from etl_craft.config.resolve import Resolver
from etl_craft.core.enums import CloningScope, enum_value
from etl_craft.core.errors import ConfigurationError
from etl_craft.core.text import ENGINE_PREFIXES

CLONING_KEYS = frozenset(
    {"Enabled", "Scope", "External_volume", "Base_location", "Every_minutes", "Lock_wait_seconds"}
)


def _scope(profiled: Profiled, path: Path) -> tuple[CloningScope, tuple[str, ...]]:
    """Read a group of tables, or the tables themselves as a list or comma-separated text."""
    written = profiled.value("Scope")
    if written is None:
        return CloningScope.CFG, ()
    items = written if isinstance(written, list) else str(written).split(",")
    tables = sorted({str(item).strip().upper() for item in items})
    if tables and all(table.startswith(("CFG_", *ENGINE_PREFIXES)) for table in tables):
        return CloningScope.ALL, tuple(tables)
    return enum_value(
        CloningScope,
        str(written),
        ConfigurationError(
            f"{path}: Cloning.Scope must be one of {', '.join(CloningScope)}, or a list of CFG_, "
            f"AUD_ and SYS_ table names, got {written!r}{profiled.hint('Scope')}"
        ),
    ), ()


def parse_cloning(
    raw: dict[str, object], global_profile: str | None, path: Path, resolver: Resolver
) -> CloningConfig:
    """Read the optional cloning section for the selected profile."""
    profiled = profiled_settings("Cloning", raw, global_profile, resolver, nested=frozenset())
    if not profiled.settings:
        return CloningConfig()
    reject_unknown(
        profiled.settings,
        CLONING_KEYS,
        "Cloning",
        path,
    )
    scope, tables = _scope(profiled, path)
    enabled = parse_bool(profiled.value("Enabled"), profiled.where("Enabled"), path, default=False)
    return CloningConfig(
        enabled=enabled and scope != CloningScope.NONE,
        scope=scope,
        tables=tables,
        external_volume=profiled.text("External_volume") or "",
        base_location=profiled.text("Base_location") or "",
        every_minutes=whole_number(
            profiled, "Every_minutes", default=15, path=path, minimum=1, maximum=525600
        ),
        lock_wait_seconds=whole_number(
            profiled, "Lock_wait_seconds", default=60, path=path, minimum=1, maximum=3600
        ),
    )
