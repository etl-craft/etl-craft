"""Host-owned lists of variable names that credential consumers may request."""

from collections.abc import Iterator
from pathlib import Path

from etl_craft.config.loader_helpers import (
    SECRETS_KEYS,
    parse_source,
    profile_blocks,
    profiled_settings,
)
from etl_craft.config.model import SourceConfig
from etl_craft.config.resolve import Resolver, profile_variable_name
from etl_craft.core.errors import ConfigurationError
from etl_craft.core.text import is_env_name

ALLOWLIST_KEYS = frozenset({"Task_secrets", "Channel_secrets"})


def connector_source(secrets: dict[str, object], path: Path, environment: Resolver) -> SourceConfig:
    """Read the provider from the flat settings, preserving errors for malformed provider fields."""
    return parse_source(
        {
            key: value
            for key, value in secrets.items()
            if key in SECRETS_KEYS or (key not in ALLOWLIST_KEYS and not isinstance(value, dict))
        },
        path,
        environment,
    )


def settings_references(raw: object) -> Iterator[tuple[str, str]]:
    """Walk written settings before profile selection, using the resolver's variable syntax."""
    pending = [("", raw)]
    seen: set[tuple[int, str]] = set()
    while pending:
        field, value = pending.pop()
        if isinstance(value, str):
            name = value.strip()
            if is_env_name(name):
                yield field, name
        elif isinstance(value, (dict, list)) and (id(value), field) not in seen:
            seen.add((id(value), field))
            if isinstance(value, dict):
                pending.extend((key, child) for key, child in value.items() if isinstance(key, str))
            else:
                pending.extend((field, child) for child in value)


def allowlists(
    secrets: dict[str, object], profile: str | None, raw: dict[str, object], resolver: Resolver
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Select one profile after checking every list against every connector profile."""
    blocks = profile_blocks(secrets)
    if not blocks and not ALLOWLIST_KEYS.intersection(secrets):
        return (), ()
    base = {key: value for key, value in secrets.items() if key not in blocks}
    profiles = {
        entry
        for section in raw.values()
        if isinstance(section, dict)
        for entry in profile_blocks(section)
    }
    infrastructure = {**raw, "Secrets": {k: v for k, v in base.items() if k not in ALLOWLIST_KEYS}}
    references = set()
    for field, name in settings_references(infrastructure):
        references.add(name)
        for environment in profiles:
            if specific := profile_variable_name(name, environment, field.lower()):
                references.add(specific)
    references.update(setting.variable for setting in resolver.sources if setting.variable)
    checked: dict[str, dict[str, tuple[str, ...]]] = {}
    for label, settings in [("Secrets", base), *((f"Secrets.{n}", b) for n, b in blocks.items())]:
        checked[label] = {
            key: validate_allowlist(settings[key], f"{label}.{key}", references, resolver.path)
            for key in sorted(ALLOWLIST_KEYS)
            if key in settings
        }
        if label != "Secrets" and (unexpected := sorted(set(settings) - ALLOWLIST_KEYS)):
            raise ConfigurationError(
                f"{resolver.path}: {label} has unsupported settings {unexpected}. "
                f"Profile blocks in Secrets take {sorted(ALLOWLIST_KEYS)}"
            )
    selection = {**blocks, **{k: v for k, v in base.items() if k in ALLOWLIST_KEYS}}
    selected = profiled_settings("Secrets", {"Secrets": selection}, profile, resolver)
    active = {**checked["Secrets"], **checked.get(f"Secrets.{selected.profile}", {})}
    return active.get("Task_secrets", ()), active.get("Channel_secrets", ())


def validate_allowlist(
    values: object, where: str, references: set[str], path: Path
) -> tuple[str, ...]:
    """Validate written names without opening the credential provider."""
    if not isinstance(values, list):
        raise ConfigurationError(f"{path}: {where} must be a list of credential variable names")
    seen: dict[str, None] = {}
    for name in values:
        if not isinstance(name, str) or not is_env_name(name):
            raise ConfigurationError(
                f"{path}: {where} expects variable names. Correct the invalid entry"
            )
        if name in seen:
            raise ConfigurationError(f"{path}: {where} contains duplicate entry {name!r}. Keep one")
        if name.upper().startswith("ETL_CRAFT_") or name in references:
            raise ConfigurationError(
                f"{path}: {where} entry {name!r} is reserved by the connector or etl-craft. "
                "Use a separate variable for the source credential"
            )
        seen[name] = None
    return tuple(seen)
