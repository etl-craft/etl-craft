"""Recorded bundle identity and materialization for local execution and API delivery."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.engine import Connection

from etl_craft.config import ConnectorConfig
from etl_craft.core.enums_config import PublishedPart
from etl_craft.core.errors import ConfigurationError, ResourceNotFoundError
from etl_craft.engine.artifacts import ArtifactStore
from etl_craft.engine.project_files import materialize
from etl_craft.engine.queries import statement

LATEST = "latest"
"""The selector that names a project's newest published bundle."""


@dataclass(frozen=True)
class Bundle:
    """An immutable manifest plus its recorded store address, never credential values."""

    bundle_id: str
    files: Mapping[str, str]
    store: str
    profile: str | None
    project: str
    """The code of the project that published it."""
    published_part: PublishedPart = PublishedPart.BOTH
    """Which part this publication changed; pre-migration NULL rows mean BOTH."""
    created_by: str = ""
    """Actor who published this bundle."""

    @classmethod
    def load(cls, conn: Connection, bundle_id: str) -> Bundle:
        """Select an exact published identity, not the current project publication."""
        row = conn.execute(statement(conn, "bundle_get"), {"bundle_id": bundle_id}).one_or_none()
        if row is None:
            raise ResourceNotFoundError(
                f"bundle {bundle_id}: missing; expected the run's recorded "
                f"publication; restore the bundle row and artifact store"
            )
        try:
            data = json.loads(row.manifest)
            # Pre-migration rows have PUBLISHED_PART IS NULL; BOTH was the only mode that existed.
            raw_part = getattr(row, "published_part", None)
            part = PublishedPart(raw_part) if raw_part else PublishedPart.BOTH
            return cls(
                bundle_id,
                data["files"],
                data["store"],
                data["profile"],
                str(row.project_code),
                part,
                str(getattr(row, "created_by", "") or ""),
            )
        except (ValueError, TypeError, KeyError) as error:
            raise ConfigurationError(
                f"bundle {bundle_id}: invalid manifest; expected its recorded "
                f"files and store; restore the manifest from backup"
            ) from error

    @classmethod
    def select(cls, conn: Connection, project_id: int | None, selector: str) -> Bundle:
        """Resolve ``latest`` or a bundle id to a publication of this project, never another's."""
        found = (
            conn.execute(statement(conn, "bundle_latest"), {"project_id": project_id})
            if selector == LATEST
            else conn.execute(
                statement(conn, "bundle_of_project"),
                {"bundle_id": selector, "project_id": project_id},
            )
        ).scalar_one_or_none()
        if found is None:
            raise ResourceNotFoundError(
                f"bundle={selector!r}: no such published bundle; expected `latest` or a bundle "
                "id recorded for this project; run `etl-craft deploy`"
            )
        return cls.load(conn, found)

    def config(self, host: ConnectorConfig) -> ConnectorConfig:
        """Pin this publication's project settings to its own project, on this host."""
        from etl_craft.config.project import pinned_config

        return pinned_config(host, self.materialize(host) / "craft-connector.yml", self.project)

    def read(self, config: ConnectorConfig, path: str) -> bytes:
        """Read one manifest file."""
        return self.reader(config)(path)

    def reader(self, config: ConnectorConfig) -> Callable[[str], bytes]:
        """Read manifest files, and only those, through one store connection."""
        store = ArtifactStore(config, self.store, self.profile)

        def read(path: str) -> bytes:
            if path not in self.files:
                raise ResourceNotFoundError(
                    f"bundle {self.bundle_id}, path={path!r}: not in manifest; "
                    f"expected a recorded file; select a manifest path"
                )
            return store.read(self.files[path])

        return read

    def materialize(self, config: ConnectorConfig, *, cache: Path | None = None) -> Path:
        """Share the same verifier and cache protocol with API-only agents."""
        return materialize(self.bundle_id, self.files, self.reader(config), cache=cache)
