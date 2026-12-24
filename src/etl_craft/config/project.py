"""Files a task names in the project directory: SQL files and Python scripts.

A task names its file by a path relative to the project directory, such as
``sql_scripts/sales/orders.sql``. The path must start with the handler's folder, stay inside it
and name a file that exists; anything else is a ``MetadataError`` that names the setting, the
value and the folder, and suggests close matches.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path, PurePosixPath

from etl_craft.config.auth import WAREHOUSES
from etl_craft.config.loader import parse_config, read_config
from etl_craft.config.managed_engine import managed_cloning_problem
from etl_craft.config.model import ConnectorConfig, SourceConfig
from etl_craft.config.resolve import source_values
from etl_craft.core.enums import Handler
from etl_craft.core.errors import ConfigurationError, MetadataError
from etl_craft.core.redaction import mask_text
from etl_craft.core.text import is_env_name, sha256_hex, suggest

WAREHOUSE_KEYS = frozenset(spec.key for spec in WAREHOUSES)
"""The keys a SQL file's warehouse variant may carry, as in ``orders.trino_iceberg.sql``."""


def connection_sha256(path: Path) -> str:
    """Hash connection definitions without resolving or retaining any credential value."""
    raw = read_config(path)
    if not isinstance(raw, dict):
        raise ConfigurationError(
            f"bundle config {path}: expected a YAML mapping; correct and republish it"
        )
    orchestration = raw.get("Orchestration")
    email: object = None
    if isinstance(orchestration, dict):
        email = {
            key: value if key == "Email" else value.get("Email")
            for key, value in orchestration.items()
            if key == "Email" or isinstance(value, dict)
        }
    secrets = raw.get("Secrets")
    try:
        encoded = json.dumps(
            {
                "Warehouse": raw.get("Warehouse"),
                "Cloning": raw.get("Cloning"),
                "Email": email,
                "Profile": secrets.get("Profile") if isinstance(secrets, dict) else None,
                "Email_profile": orchestration.get("Profile")
                if isinstance(orchestration, dict)
                else None,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    except (TypeError, ValueError) as error:
        raise ConfigurationError(
            f"bundle config {path}: unsupported connection value ({error}); expected plain "
            "YAML strings, numbers, flags, lists and mappings; correct the connection sections"
        ) from None
    return sha256_hex(encoded)


def sql_script(config: ConnectorConfig, name: str, *, setting: str = "SCRIPT_FILE") -> Path:
    """Return the ``.sql`` file ``name`` runs on this project's warehouse.

    That is its variant for the warehouse (``orders.trino_iceberg.sql`` beside
    ``orders.sql``) when one exists, otherwise ``name`` itself.
    """
    from etl_craft.config.targets import active_warehouse

    directory = config.sql_scripts_dir
    written = PurePosixPath(name.strip())
    folder = directory.parent.joinpath(*written.parent.parts)
    if written.parts[:1] == (directory.name,) and ".." not in written.parts and folder.is_dir():
        siblings = (
            (PurePosixPath(*written.parent.parts) / path.name).as_posix()
            for path in folder.iterdir()
            if path.is_file()
        )
        name = script_variant(name, siblings, lambda: active_warehouse(config).key, setting=setting)
    return project_file(directory, name, setting=setting, suffix=".sql")


def script_variant(
    name: str, files: Iterable[str], warehouse: Callable[[], str], *, setting: str = "SCRIPT_FILE"
) -> str:
    """Choose the project file a task's ``.sql`` ``name`` runs on its warehouse.

    ``files`` are project-relative file names; ``warehouse`` returns the project's warehouse
    key and is asked only when ``name`` has variants. A task names the base file; naming a
    variant, a misspelled variant key, or variants without one for this warehouse and no base
    file is a ``MetadataError``.
    """
    written = PurePosixPath(name.strip())
    where = f"{setting}={name!r}"
    marker = PurePosixPath(written.stem).suffix.removeprefix(".")
    if marker in WAREHOUSE_KEYS:
        base = written.with_name(written.stem.removesuffix(f".{marker}") + written.suffix)
        raise MetadataError(
            f"{where} names the {marker} variant of {base.as_posix()}; expected the base file "
            f"name; set {setting}={base.as_posix()!r} and each warehouse runs its own variant"
        )
    names = set(files)
    variants = {
        path.stem[len(written.stem) + 1 :]: path.as_posix()
        for path in map(PurePosixPath, names)
        if path.parent == written.parent
        and path.suffix == written.suffix
        and path.stem.startswith(f"{written.stem}.")
        and "." not in path.stem[len(written.stem) + 1 :]
    }
    keys = sorted(WAREHOUSE_KEYS)
    for key, path in sorted(variants.items()):
        if key not in WAREHOUSE_KEYS and (close := suggest(key, keys)):
            raise MetadataError(
                f"{where}: variant {path} names warehouse {key!r}; expected one of "
                f"{', '.join(keys)} (did you mean {close[0]}?); rename the file"
            )
    found = {key: path for key, path in variants.items() if key in WAREHOUSE_KEYS}
    if not found:
        return name
    key = warehouse()
    if key in found:
        return found[key]
    if written.as_posix() in names:
        return name
    wanted = written.with_name(f"{written.stem}.{key}{written.suffix}").as_posix()
    raise MetadataError(
        f"{where}: no SQL for warehouse {key}; found {', '.join(sorted(found.values()))} "
        f"and no base file; add {wanted} or {written.as_posix()}"
    )


def python_script(config: ConnectorConfig, name: str, *, setting: str = "SCRIPT_FILE") -> Path:
    """Return the ``.py`` script ``name``, a project path inside ``python_scripts/``."""
    return project_file(config.python_scripts_dir, name, setting=setting, suffix=".py")


def validation_script(config: ConnectorConfig, name: str) -> Path:
    """Return the ``.py`` script ``name``, a project path inside ``validation_scripts/``."""
    return project_file(config.validation_scripts_dir, name, setting="SCRIPT_FILE", suffix=".py")


def task_script(config: ConnectorConfig, handler: str, name: str) -> Path | None:
    """Return the Python file a ``PYTHON`` or ``FILE_VALIDATION`` task runs; else ``None``."""
    if handler == Handler.PYTHON:
        return python_script(config, name)
    if handler == Handler.FILE_VALIDATION:
        return validation_script(config, name)
    return None


def project_file(directory: Path, name: str, *, setting: str, suffix: str) -> Path:
    """Return project path ``name`` inside ``directory``; ``MetadataError`` when unusable."""
    written = name.strip()
    where = f"{setting}={name!r}"
    folder = directory.name
    example = f"'{folder}/sales/orders{suffix}'"
    if not written:
        raise MetadataError(f"{where} is empty; name a {suffix} file such as {example}")
    relative = PurePosixPath(written)
    if relative.is_absolute() or ".." in relative.parts:
        raise MetadataError(
            f"{where} must be a path relative to the project directory {directory.parent}, "
            f"without '..', such as {example}"
        )
    if relative.parts[:1] != (folder,):
        raise MetadataError(
            f"{where} must start with {folder}/: paths are relative to the project directory, "
            f"so write '{folder}/{written}' for a file in {directory}"
        )
    if relative.suffix != suffix:
        raise MetadataError(f"{where} must name a {suffix} file")
    if not directory.is_dir():
        raise MetadataError(f"{where}: the project has no {folder}/ folder (expected {directory})")
    path = directory.parent.joinpath(*relative.parts)
    if not path.resolve().is_relative_to(directory.resolve()):
        raise MetadataError(
            f"{where}: {path} resolves outside {directory}; keep the file inside that folder"
        )
    if not path.is_file():
        known = sorted(
            p.relative_to(directory).as_posix()
            for p in directory.rglob(f"*{suffix}")
            if p.is_file()
        )
        hints = suggest(PurePosixPath(*relative.parts[1:]).as_posix(), known)
        hint = f" — did you mean: {', '.join(f'{folder}/{h}' for h in hints)}" if hints else ""
        raise MetadataError(f"{where}: no such file {path}{hint}")
    if not os.access(path, os.R_OK):
        raise MetadataError(f"{where}: {path} is not readable")
    return path


def pinned_config(host: ConnectorConfig, path: Path, project: str) -> ConnectorConfig:
    """Pin a published project's settings to the project that owns the publication.

    The connector may leave ``Orchestration.Project`` unset; publication refuses one that names
    another project.
    """
    return replace(project_config(host, path), project=project)


def project_config(host: ConnectorConfig, path: Path) -> ConnectorConfig:
    """Pin project files without distributing Engine DB or artifact-store credentials."""
    try:
        raw = read_config(path)
    except (ConfigurationError, OSError, UnicodeError) as error:
        raise ConfigurationError(
            f"bundle config {path}: invalid or unreadable YAML ({type(error).__name__}); "
            "expected a UTF-8 project mapping; validate the source config and republish it"
        ) from None
    if not isinstance(raw, dict) or not isinstance(raw.get("Secrets"), dict):
        raise ConfigurationError(
            f"bundle config {path}: invalid Secrets section; expected a project "
            f"mapping; correct and republish it"
        )
    raw["Secrets"]["Source_type"] = host.source.type
    if host.source.path is not None:
        raw["Secrets"]["Path"] = host.source.path
    else:
        raw["Secrets"].pop("Path", None)
    # Infrastructure credentials and deployment roles belong to this host.
    for name in (
        "Engine",
        "Auth",
        "Object_stores",
        "Artifacts",
        "Logs",
        "Deployment",
        "Docs_site",
        "Retention",
    ):
        raw.pop(name, None)
    if isinstance(raw.get("Uploads"), dict):
        raw["Uploads"].pop("Archive_to", None)
    bootstrap = host._host_config_path or host.config_path
    try:
        pinned = parse_config(raw, bootstrap or path, agent=True)
    except ConfigurationError as error:
        detail = _safe_bundle_detail(error, raw, host.source, bootstrap or path)
        raise ConfigurationError(
            f"bundle config {path}: {detail} "
            "(validate the source config locally and republish; resolved host values are withheld)"
        ) from None
    scoped = replace(
        pinned,
        config_path=path,
        _host_config_path=bootstrap or host.project_dir / "craft-connector.yml",
        source=host.source,
        engine=host.engine,
        db_pool_size=host.db_pool_size,
        warehouse=pinned.warehouse,
        warehouse_table_format=pinned.warehouse_table_format,
        email=pinned.email,
        cloning=pinned.cloning,
        docs_site=host.docs_site,
        auth=host.auth,
        retention=host.retention,
        uploads=replace(pinned.uploads, archive_to=host.uploads.archive_to),
        deployment=host.deployment,
        sizing=host.sizing,
        api_address=host.api_address,
        artifacts=host.artifacts,
        logs=host.logs,
        object_stores=host.object_stores,
        log_dir=host.log_dir,
        max_warehouse_queries=pinned.max_warehouse_queries,
        limits=replace(
            pinned.limits,
            max_parallel_tasks=host.limits.max_parallel_tasks,
            local_python_slots=host.limits.local_python_slots,
            local_warehouse_slots=host.limits.local_warehouse_slots,
            shutdown_grace_seconds=host.limits.shutdown_grace_seconds,
            engine_db_outage_seconds=host.limits.engine_db_outage_seconds,
        ),
    )
    if problem := managed_cloning_problem(scoped.engine, scoped.cloning):
        raise ConfigurationError(f"bundle config {path}: {problem}")
    return scoped


def _safe_bundle_detail(
    error: ConfigurationError, raw: dict[str, object], source: SourceConfig, parsed_path: Path
) -> str:
    """Keep the setting key path and expectation while withholding resolved host values."""
    detail = mask_text(str(error))
    prefix = f"{parsed_path}: "
    if detail.startswith(prefix):
        detail = detail[len(prefix) :]
    referenced = _referenced_variables(raw)
    try:
        resolved = source_values(source)
    except ConfigurationError:
        resolved = {}
    withheld = sorted(
        {value for name in referenced if (value := resolved.get(name))},
        key=len,
        reverse=True,
    )
    for value in withheld:
        detail = detail.replace(value, "[withheld]")
    return detail


def _referenced_variables(node: object) -> set[str]:
    """Return every variable name referenced in ``raw`` config values."""
    names: set[str] = set()
    if isinstance(node, dict):
        for value in node.values():
            names.update(_referenced_variables(value))
    elif isinstance(node, list):
        for item in node:
            names.update(_referenced_variables(item))
    elif isinstance(node, str) and is_env_name(node.strip()):
        names.add(node.strip())
    return names
