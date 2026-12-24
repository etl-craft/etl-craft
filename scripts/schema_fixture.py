"""Record and check the released Engine DB fixture of a version.

``tests/fixtures/schemas/<version>/`` is keyed by the release version: an ``aN``, ``bN`` or
``rcN`` pre-release ships the schema of the release it precedes and shares its folder. It holds,
per dialect, the packaged ``schema.sql`` byte for byte (``<dialect>.sql``) and the
``SCHEMA_MIGRATIONS`` rows that version's ``init-db`` stored in a fresh database
(``<dialect>-ledger.json``). The upgrade tests replay both. ``write`` runs the checkout's own
``init-db`` against a fresh SQLite file and a fresh PostgreSQL database (the local service,
``ETL_CRAFT_TEST_POSTGRES`` or ``localhost:55432``); ``check`` lets the release gate refuse a
version without a fixture that matches its packaged schema. Writing a fixture that already
matches its packaged schema changes nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path
from typing import Any

DIALECTS = ("postgres", "sqlite")
COLUMNS = ("source", "version", "checksum", "applied_at", "project_id")
BASELINE = "baseline-0.9.0"
CONNECTOR = """Secrets:
  Source_type: ENVIRONMENT
  Profile: dev

Orchestration:
  Project: default

Engine:
{engine}
Warehouse:
  Name: DuckDB
  dev:
    Jdbc_url: jdbc:duckdb:warehouse.duckdb
    Schema: main
"""
SQLITE_ENGINE = """  Name: SQLite
  dev:
    Jdbc_url: jdbc:sqlite:engine.db
    Schema: main
"""
POSTGRES_ENGINE = """  Name: PostgreSQL
  dev:
    Jdbc_url: FIXTURE_ENGINE_URL
    Schema: etl_craft
    User: FIXTURE_ENGINE_USER
    Auth_mode: PASSWORD
    Secret: FIXTURE_ENGINE_SECRET
"""


def fixture_dir(repo: Path, version: str) -> Path:
    release = re.sub(r"(a|b|rc)\d+$", "", version)
    return repo / "tests" / "fixtures" / "schemas" / release


def packaged_schema(repo: Path, dialect: str) -> Path:
    return repo / "src" / "etl_craft" / "dialects" / "engine" / dialect / "schema.sql"


def check(version: str, repo: Path) -> list[str]:
    """Name every way the fixture of ``version`` is missing or differs from its package."""
    folder = fixture_dir(repo, version)
    remedy = f"run `make release-prepare VERSION={version}` with `make services-up` first"
    problems = []
    for dialect in DIALECTS:
        schema, ledger = folder / f"{dialect}.sql", folder / f"{dialect}-ledger.json"
        if not schema.is_file() or not ledger.is_file():
            problems.append(
                f"{folder.relative_to(repo)}: {dialect} fixture missing (found "
                f"schema={schema.is_file()}, ledger={ledger.is_file()}); expected both; {remedy}"
            )
            continue
        if schema.read_bytes() != packaged_schema(repo, dialect).read_bytes():
            problems.append(
                f"{schema.relative_to(repo)}: differs from the packaged {dialect} schema.sql; "
                f"expected the schema {version} ships; {remedy}"
            )
        baseline = [row for row in json.loads(ledger.read_text()) if row["version"] == BASELINE]
        expected = hashlib.sha256(schema.read_bytes()).hexdigest()
        found = baseline[0]["checksum"] if len(baseline) == 1 else None
        if found != expected:
            problems.append(
                f"{ledger.relative_to(repo)}: {BASELINE} checksum {found!r}; expected "
                f"{expected!r}, the checksum of {schema.name}; {remedy}"
            )
    return problems


def write(version: str, repo: Path) -> None:
    """Copy the packaged schemas and dump the ledgers the checkout's ``init-db`` stores."""
    folder = fixture_dir(repo, version)
    if folder.exists():
        if not check(version, repo):
            return
        raise ValueError(
            f"{folder.relative_to(repo)} already exists and differs from the packaged schema; "
            "a released fixture is final. Before the version is tagged, delete the folder and "
            "write it again"
        )
    with tempfile.TemporaryDirectory() as work:
        rows = {"sqlite": _sqlite_ledger(Path(work)), "postgres": _postgres_ledger(Path(work))}
    folder.mkdir(parents=True)
    for dialect in DIALECTS:
        shutil.copyfile(packaged_schema(repo, dialect), folder / f"{dialect}.sql")
        (folder / f"{dialect}-ledger.json").write_text(json.dumps(rows[dialect], indent=2) + "\n")


def _init_db(project: Path, engine: str, env: dict[str, str] | None = None) -> None:
    project.mkdir()
    (project / "craft-connector.yml").write_text(CONNECTOR.format(engine=engine))
    done = subprocess.run(
        [sys.executable, "-m", "etl_craft", "init-db"],
        cwd=project,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
    )
    if done.returncode:
        raise ValueError(
            f"init-db for the {project.name} fixture exited {done.returncode}: "
            f"{done.stderr.strip() or done.stdout.strip()}"
        )


def _rows(found: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    return [dict(zip(COLUMNS, (*row[:3], str(row[3]), row[4]), strict=True)) for row in found]


def _sqlite_ledger(work: Path) -> list[dict[str, Any]]:
    _init_db(work / "sqlite", SQLITE_ENGINE)
    with sqlite3.connect(work / "sqlite" / "engine.db") as conn:
        return _rows(
            conn.execute(
                "SELECT SOURCE, VERSION, CHECKSUM, APPLIED_AT, PROJECT_ID "
                "FROM SCHEMA_MIGRATIONS ORDER BY VERSION"
            ).fetchall()
        )


def _postgres_ledger(work: Path) -> list[dict[str, Any]]:
    import psycopg

    host, _, port = os.environ.get("ETL_CRAFT_TEST_POSTGRES", "localhost:55432").partition(":")
    login = f"host={host} port={port or 5432} user=etl_craft password=etl_craft"
    name = f"release_fixture_{uuid.uuid4().hex[:12]}"
    try:
        with psycopg.connect(f"{login} dbname=etl_craft", autocommit=True) as admin:
            admin.execute(f'CREATE DATABASE "{name}"')
    except psycopg.OperationalError as error:
        raise ValueError(
            f"PostgreSQL at {host}:{port or 5432}: {error}; expected the local service; "
            "run `make services-up` or set ETL_CRAFT_TEST_POSTGRES"
        ) from error
    try:
        with psycopg.connect(f"{login} dbname={name}", autocommit=True) as conn:
            conn.execute("CREATE SCHEMA etl_craft")
        _init_db(
            work / "postgres",
            POSTGRES_ENGINE,
            {
                "FIXTURE_ENGINE_URL": f"jdbc:postgresql://{host}:{port or 5432}/{name}",
                "FIXTURE_ENGINE_USER": "etl_craft",
                "FIXTURE_ENGINE_SECRET": "etl_craft",
            },
        )
        with psycopg.connect(f"{login} dbname={name}") as conn:
            return _rows(
                conn.execute(
                    "SELECT source, version, checksum, applied_at, project_id "
                    "FROM etl_craft.schema_migrations ORDER BY version"
                ).fetchall()
            )
    finally:
        with psycopg.connect(f"{login} dbname=etl_craft", autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}"')


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: python scripts/schema_fixture.py <version>  (needs make services-up)")
    write(sys.argv[1], Path(__file__).resolve().parents[1])
