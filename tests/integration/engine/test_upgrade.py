"""An Engine DB made by a published release upgrades in place to exactly a fresh install.

``tests/fixtures/schemas/<version>/`` holds each published release's packaged schema as tagged,
from the 0.9.0 baseline on. Each is installed with the ledger that release recorded, given real
rows, and migrated; the result must match ``init-db`` on today's schema in columns,
constraints, indexes and triggers, and keep every row it had. An Engine DB created by a 0.9.0
alpha is refused unchanged.
"""

import hashlib
import json
import shutil
from dataclasses import replace

import pytest
from sqlalchemy import inspect, text

from etl_craft.core.actor import SYSTEM_ACTOR, acting_as
from etl_craft.core.errors import MigrationError
from etl_craft.dialects.engine import build_engine
from etl_craft.dialects.engine.base import EngineDialect
from etl_craft.engine import migrations
from etl_craft.engine.migrations import apply_pending_migrations
from etl_craft.engine.schema import init_db
from fixtures.catalog import snapshot
from fixtures.engine_db import engine_config, sqlite_engine_db
from fixtures.metadata import add_pipeline, add_task, start_run
from fixtures.released_schema import RELEASES, SCHEMAS, install, kind
from fixtures.released_schema import ledger as released_ledger

pytestmark = pytest.mark.usefixtures("selected_default_project")

CHECK = "b" * 64


def seed(engine):
    """Write a run with a dependency and an event wait at 30 looks, and two erasure entries."""
    with acting_as(SYSTEM_ACTOR), engine.begin() as conn:
        pipeline = add_pipeline(conn, "KEPT")
        task = add_task(conn, pipeline, "wait", "EVENT_WAIT", EVENT_FILE="inbox/*")
        run = start_run(conn, pipeline)
        conn.execute(
            text(
                "INSERT INTO AUD_GATE_WAITS (PIPELINE_RUN_ID, TASK_ID, FIRST_CHECK_AT, "
                "NEXT_CHECK_AT, LOOKS, WAIT_UNTIL, WAIT_KIND) VALUES "
                "(:run, NULL, '2026-12-01 00:00:00+00:00', NULL, 30, "
                "'2026-12-02 00:00:00+00:00', 'DEPENDENCY'), "
                "(:run, :task, '2026-12-01 00:00:00+00:00', '2026-12-01 01:00:00+00:00', 30, "
                "NULL, 'EVENT')"
            ),
            {"run": run, "task": task},
        )
        for key, lifted in (("active", False), ("lifted", True)):
            conn.execute(
                text(
                    "INSERT INTO AUD_ERASURE_SUBJECTS (PROJECT_ID, TABLE_NAME, COLUMN_NAME, "
                    "SUBJECT_KEY, KEY_HMAC, KEY_CHECK, ACTIVE_FLAG, REASON, CREATED_BY, "
                    "CREATED_AT, LIFTED_BY, LIFTED_AT, LIFT_REASON) VALUES (1, 'db.s.t', 'email', "
                    ":key, :hmac, :check, :flag, 'subject request', 'owner', "
                    "'2026-12-01 00:00:00+00:00', :by, :at, :why)"
                ),
                {
                    "key": key,
                    "hmac": hashlib.sha256(key.encode()).hexdigest(),
                    "check": CHECK,
                    "flag": "N" if lifted else "Y",
                    "by": "owner" if lifted else None,
                    "at": "2026-12-02 00:00:00+00:00" if lifted else None,
                    "why": "request withdrawn" if lifted else None,
                },
            )
    return run, task


def contents(engine):
    """Every row of every table, by named column."""
    with engine.connect() as conn:
        found = {}
        for table in inspect(conn).get_table_names():
            columns = [column["name"] for column in inspect(conn).get_columns(table)]
            rows = conn.execute(text(f'SELECT * FROM "{table}"')).mappings().all()
            found[table.upper()] = (
                columns,
                [{name: json.dumps(row[name], default=str) for name in columns} for row in rows],
            )
    return found


def assert_kept(before, after):
    for table, (columns, rows) in before.items():
        kept = [{name: row[name] for name in columns} for row in after[table][1]]
        for row in rows:
            assert row in kept, (table, row)


def fresh(db, tmp_path):
    if db.engine.dialect.name == "postgresql":
        with db.engine.begin() as conn:
            conn.execute(text("CREATE SCHEMA fresh"))
        return build_engine(engine_config(replace(db.config.engine, schema="fresh")))
    directory = tmp_path / "fresh"
    directory.mkdir()
    return sqlite_engine_db(directory).engine


def ledger(engine):
    with engine.connect() as conn:
        rows = conn.execute(
            text("SELECT VERSION AS version, CHECKSUM AS checksum FROM SCHEMA_MIGRATIONS")
        ).all()
    return {row.version: row.checksum for row in rows}


@pytest.mark.parametrize("release", RELEASES)
def test_a_published_engine_db_upgrades_in_place_to_a_fresh_install(
    empty_engine_db, release, tmp_path
):
    db = empty_engine_db
    install(db, release)
    seed(db.engine)
    before = contents(db.engine)

    stream = migrations.migration_streams(db.engine)[0]
    recorded = {row["version"] for row in released_ledger(release, kind(db))}
    with acting_as(SYSTEM_ACTOR):
        assert apply_pending_migrations(db.engine) == [
            file.version for file in stream.files if file.version not in recorded
        ]

    assert_kept(before, contents(db.engine))
    assert {file.version: file.checksum for file in stream.files}.items() <= ledger(
        db.engine
    ).items()
    other = fresh(db, tmp_path)
    try:
        with acting_as(SYSTEM_ACTOR):
            init_db(other)
        upgraded = snapshot(db.engine)
        for section, expected in snapshot(other).items():
            assert upgraded[section] == expected, section
    finally:
        other.dispose()
    with acting_as(SYSTEM_ACTOR):
        assert apply_pending_migrations(db.engine) == []


@pytest.mark.unit
def test_the_first_schema_fixture_is_the_0_9_0_baseline():
    assert RELEASES[0] == "0.9.0"
    assert not [release for release in RELEASES if "a" in release.split(".")[-1]]


def test_a_new_engine_db_records_only_the_schema_file_that_created_it(empty_engine_db):
    db = empty_engine_db
    with acting_as(SYSTEM_ACTOR):
        init_db(db.engine)
    schema = db.dialect.schema_path().read_bytes()
    assert ledger(db.engine) == {migrations.BASELINE: hashlib.sha256(schema).hexdigest()}
    with acting_as(SYSTEM_ACTOR):
        assert apply_pending_migrations(db.engine) == []


ALPHA_LEDGERS = {
    "0.9.0a1 to 0.9.0a4": None,
    "0.9.0a5 or a later alpha": "0002_gate_wait_looks_by_kind.sql",
    "0.9.0a13 or a later alpha": "0006_clone_baseline_version.sql",
    "a build after 0.9.0a13 or a later alpha": "0009_bundle_published_part.sql",
}


@pytest.mark.parametrize("found", ALPHA_LEDGERS)
def test_an_alpha_engine_db_is_refused_unchanged_with_the_fresh_install_remedy(
    empty_engine_db, found
):
    db = empty_engine_db
    with acting_as(SYSTEM_ACTOR):
        init_db(db.engine)
    alpha = ALPHA_LEDGERS[found]
    with acting_as(SYSTEM_ACTOR), db.engine.begin() as conn:
        if alpha is None:
            conn.execute(
                text("UPDATE SCHEMA_MIGRATIONS SET CHECKSUM=:checksum WHERE VERSION=:baseline"),
                {
                    "checksum": hashlib.sha256(migrations.BASELINE.encode()).hexdigest(),
                    "baseline": migrations.BASELINE,
                },
            )
        else:
            conn.execute(
                text(
                    "INSERT INTO SCHEMA_MIGRATIONS (SOURCE, VERSION, CHECKSUM) "
                    "VALUES ('ENGINE', :version, :checksum)"
                ),
                {"version": alpha, "checksum": "c" * 64},
            )
    before = snapshot(db.engine), contents(db.engine)

    for check in (apply_pending_migrations, migrations.pending_migrations):
        with acting_as(SYSTEM_ACTOR), pytest.raises(MigrationError) as refused:
            check(db.engine)
        message = str(refused.value)
        assert f"created by etl-craft {found}" in message
        if alpha is not None:
            assert f"engine/{alpha}" in message
        assert "Nothing was changed" in message
        assert "`etl-craft init-db`" in message
        assert "alpha run history is not migrated" in message
    assert (snapshot(db.engine), contents(db.engine)) == before


THROWAWAY = "9999_upgrade_test_table.sql"
TABLE = "CREATE TABLE UPGRADE_TEST_TABLE (UPGRADE_TEST_ID INTEGER PRIMARY KEY, NOTE VARCHAR(40));\n"


@pytest.fixture
def next_migration(monkeypatch, tmp_path):
    """Ship one more migration the way a real one ships: its file and both schema.sql edits."""
    packaged = {}

    def copy(self):
        name = self.directory.name
        if name not in packaged:
            target = tmp_path / "packaged" / name
            shutil.copytree(self.directory / "migrations", target / "migrations")
            (target / "migrations" / THROWAWAY).write_text(TABLE)
            schema = (self.directory / "schema.sql").read_text()
            (target / "schema.sql").write_text(schema + "\n" + TABLE)
            packaged[name] = target
        return packaged[name]

    monkeypatch.setattr(EngineDialect, "migrations_dir", lambda self: copy(self) / "migrations")
    monkeypatch.setattr(EngineDialect, "schema_path", lambda self: copy(self) / "schema.sql")


def test_a_0_9_0_engine_db_takes_a_later_migration(empty_engine_db, next_migration, tmp_path):
    """0.9.0 recorded its schema.sql checksum; a later release edits schema.sql and upgrades."""
    db = empty_engine_db
    install(db, "0.9.0")
    seed(db.engine)
    before = contents(db.engine)

    with acting_as(SYSTEM_ACTOR):
        applied = apply_pending_migrations(db.engine)
    assert THROWAWAY in applied

    assert_kept(before, contents(db.engine))
    assert (
        ledger(db.engine)[migrations.BASELINE]
        == hashlib.sha256((SCHEMAS / "0.9.0" / f"{kind(db)}.sql").read_bytes()).hexdigest()
    )
    other = fresh(db, tmp_path)
    try:
        with acting_as(SYSTEM_ACTOR):
            init_db(other)
        upgraded = snapshot(db.engine)
        for section, expected in snapshot(other).items():
            assert upgraded[section] == expected, section
    finally:
        other.dispose()
