"""The declared deployment shape: ``Deployment.Topology``."""

from __future__ import annotations

import ipaddress

from etl_craft.config.auth import EngineSpec
from etl_craft.config.loader_helpers import (
    mapping,
    profile_blocks,
    profiled_settings,
    reject_unknown,
)
from etl_craft.config.model import parse_api_address
from etl_craft.config.resolve import Resolver
from etl_craft.core.enums import DeploymentTopology, enum_value
from etl_craft.core.errors import ConfigurationError

DEPLOYMENT_KEYS = frozenset({"Topology"})


def parse_deployment(
    raw: dict[str, object],
    global_profile: str | None,
    resolver: Resolver,
    *,
    engine: EngineSpec,
    api_address: str,
) -> DeploymentTopology | None:
    """Read the topology selected for this environment."""
    path = resolver.path
    section = mapping(raw, "Deployment", path, required=False)
    old = resolver.resolve(section.get("Profile"), "Deployment.Profile")
    if "Profile" in section:
        if isinstance(old, str) and old in DeploymentTopology.__members__:
            raise ConfigurationError(
                f"{path}: Deployment.Profile={old!r}; use Deployment.Topology: {old}"
            )
        if not profile_blocks(section):
            raise ConfigurationError(f"{path}: Deployment: unknown key Profile; expected Topology")
    settings = profiled_settings("Deployment", raw, global_profile, resolver)
    reject_unknown(settings.settings, DEPLOYMENT_KEYS, "Deployment", path)
    written = settings.text("Topology")
    if written is None:
        return None
    profile = enum_value(
        DeploymentTopology,
        written,
        ConfigurationError(
            f"{path}: Deployment.Topology={written!r}; expected one of "
            f"{', '.join(DeploymentTopology)}{resolver.hint('Deployment.Topology')}"
        ),
    )
    if profile == DeploymentTopology.CONTROLLER_AGENTS and not engine.shared_by_hosts:
        raise ConfigurationError(
            f"{path}: Deployment.Topology is CONTROLLER_AGENTS, but the Engine DB is "
            f"{engine.display_name}; "
            "agents share one PostgreSQL Engine DB. Use a PostgreSQL Engine profile, or choose "
            "LAPTOP or CONTROLLER"
        )
    host, _ = parse_api_address(api_address)
    if profile == DeploymentTopology.LAPTOP and not _loopback(host):
        raise ConfigurationError(
            f"{path}: Deployment.Topology is LAPTOP, but Orchestration.Api_address={api_address!r} "
            "listens beyond this machine; a laptop controller binds to loopback. Use 127.0.0.1, "
            "or choose the CONTROLLER topology"
        )
    return profile


def _loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
