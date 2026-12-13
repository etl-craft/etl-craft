"""An Engine DB made by a published release upgrades in place to exactly a fresh install.

``tests/fixtures/schemas/<version>/`` holds each published release's packaged schema as tagged.
Each is installed with the ledger that release recorded, given real rows, and migrated; the
result must match ``init-db`` on today's schema in columns, constraints, indexes and triggers,
and keep every row it had.
"""

import hashlib
import json
import shutil
from dataclasses import replace

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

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

ERASURE = "0001_erasure_write_action.sql"
LOOKS = "0002_gate_wait_looks_by_kind.sql"
# Releases whose ledger names only the baseline label, recognised once from their catalog, and
# the migrations each one's schema lacks. Later releases record every migration they contain.
RECOGNISED = {
    "0.9.0a1": [ERASURE, LOOKS],
    "0.9.0a2": [LOOKS],
    "0.9.0a3": [],
    "0.9.0a4": [],
}
HMAC, CHECK = "a" * 64, "b" * 64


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


def seed_alert(engine, run):
    """Keep an existing terminal delivery on the published schema through upgrade."""
    with acting_as(SYSTEM_ACTOR), engine.begin() as conn:
        channel = conn.execute(
            text(
                "INSERT INTO CFG_ALERT_CHANNELS (PROJECT_ID, CHANNEL_NAME, KIND, RECIPIENTS) "
                "VALUES (1, 'ops', 'EMAIL', 'ops@example.com') RETURNING CHANNEL_ID"
            )
        ).scalar_one()
        return conn.execute(
            text(
                "INSERT INTO AUD_ALERT_DELIVERIES (CHANNEL_ID, PIPELINE_RUN_ID, SOURCE_RUN_ID, "
                "EVENT_ID, TRIGGER, ATTEMPT_NUMBER, STATUS, CREATED_BY, CREATED_BY_KIND, "
                "CREATED_AT) VALUES (:channel, :run, :run, 'kept', 'FAILURE', 1, 'SENT', "
                ":actor, :kind, '2026-12-01 00:00:00+00:00') RETURNING DELIVERY_ID"
            ),
            {"channel": channel, "run": run, "actor": SYSTEM_ACTOR.name, "kind": SYSTEM_ACTOR.kind},
        ).scalar_one()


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


def recognitions(engine):
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT ACTOR AS actor, ARGUMENTS AS arguments FROM AUD_ACTIONS "
                "WHERE COMMAND='migrate'"
            )
        ).all()
    return [
        (row.actor, row.arguments if isinstance(row.arguments, dict) else json.loads(row.arguments))
        for row in rows
    ]


@pytest.mark.parametrize("release", RELEASES)
def test_a_published_engine_db_upgrades_in_place_to_a_fresh_install(
    empty_engine_db, release, tmp_path
):
    db = empty_engine_db
    install(db, release)
    run, _ = seed(db.engine)
    delivery = seed_alert(db.engine, run)
    before = contents(db.engine)

    stream = migrations.migration_streams(db.engine)[0]
    recorded = {row["version"] for row in released_ledger(release, kind(db))}
    expected = (
        RECOGNISED[release]
        + [file.version for file in stream.files if file.version not in {ERASURE, LOOKS}]
        if release in RECOGNISED
        else [file.version for file in stream.files if file.version not in recorded]
    )
    with acting_as(SYSTEM_ACTOR):
        assert apply_pending_migrations(db.engine) == expected

    after = contents(db.engine)
    assert_kept(before, after)
    with db.engine.connect() as conn:
        actions = conn.execute(
            text("SELECT SUBJECT_KEY AS k, WRITE_ACTION AS a FROM AUD_ERASURE_SUBJECTS")
        ).all()
        old_delivery = conn.execute(
            text("SELECT STATUS AS status FROM AUD_ALERT_DELIVERIES WHERE DELIVERY_ID=:id"),
            {"id": delivery},
        ).scalar_one()
        assert old_delivery == "SENT"
        assert (
            conn.execute(text("SELECT count(*) FROM AUD_ALERT_EVENT_DELIVERIES")).scalar_one() == 0
        )
    assert {row.k: row.a for row in actions} == {"active": "DROP", "lifted": "DROP"}
    assert {file.version: file.checksum for file in stream.files}.items() <= ledger(
        db.engine
    ).items()
    if release in RECOGNISED:
        [(actor, arguments)] = recognitions(db.engine)
        assert actor == SYSTEM_ACTOR.name
        assert arguments["recorded"] == [
            name for name in (ERASURE, LOOKS) if name not in RECOGNISED[release]
        ]
        assert release in arguments["recognised"]
        assert "already contains" in arguments["reason"]
    else:
        assert recognitions(db.engine) == []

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
    assert len(recognitions(db.engine)) == (release in RECOGNISED)


def test_an_a2_engine_db_takes_the_a3_event_wait_limit(empty_engine_db):
    db = empty_engine_db
    install(db, "0.9.0a2")
    run, task = seed(db.engine)
    look = text("UPDATE AUD_GATE_WAITS SET LOOKS=31 WHERE PIPELINE_RUN_ID=:run AND WAIT_KIND=:kind")
    with pytest.raises(IntegrityError), acting_as(SYSTEM_ACTOR), db.engine.begin() as conn:
        conn.execute(look, {"run": run, "kind": "EVENT"})

    with acting_as(SYSTEM_ACTOR):
        assert LOOKS in apply_pending_migrations(db.engine)

    with acting_as(SYSTEM_ACTOR), db.engine.begin() as conn:
        conn.execute(look, {"run": run, "kind": "EVENT"})
    with pytest.raises(IntegrityError), acting_as(SYSTEM_ACTOR), db.engine.begin() as conn:
        conn.execute(look, {"run": run, "kind": "DEPENDENCY"})
    with db.engine.connect() as conn:
        looks = conn.execute(
            text("SELECT LOOKS AS looks FROM AUD_GATE_WAITS WHERE TASK_ID=:task"), {"task": task}
        ).scalar_one()
    assert looks == 31


def test_an_engine_db_matching_no_published_state_is_refused_unchanged(empty_engine_db):
    db = empty_engine_db
    install(db, "0.9.0a1")
    # An a1 table with the a3 CHECK: a mixture no published release created.
    with acting_as(SYSTEM_ACTOR), db.engine.begin() as conn:
        migration = db.dialect.migrations_dir() / LOOKS
        for statement in db.dialect.split_statements(migration.read_text()):
            conn.exec_driver_sql(statement)
    before = snapshot(db.engine), contents(db.engine)

    with (
        acting_as(SYSTEM_ACTOR),
        pytest.raises(MigrationError, match="matches none of them") as refused,
    ):
        apply_pending_migrations(db.engine)

    message = str(refused.value)
    assert "WRITE_ACTION absent" in message
    assert "0.9.0a2: WRITE_ACTION present" in message
    assert "Report this as an etl-craft defect" in message
    assert (snapshot(db.engine), contents(db.engine)) == before


def test_a_new_engine_db_records_the_schema_file_that_created_it(empty_engine_db):
    db = empty_engine_db
    with acting_as(SYSTEM_ACTOR):
        init_db(db.engine)
    recorded = ledger(db.engine)
    schema = db.dialect.schema_path().read_bytes()
    assert recorded[migrations.BASELINE] == hashlib.sha256(schema).hexdigest()
    assert {ERASURE, LOOKS} <= set(recorded)
    with acting_as(SYSTEM_ACTOR):
        assert apply_pending_migrations(db.engine) == []
    assert recognitions(db.engine) == []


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


def test_an_a5_engine_db_takes_a_later_migration_without_recognition(
    empty_engine_db, next_migration, tmp_path
):
    """a5 recorded its schema.sql checksum; a later release edits schema.sql and still upgrades."""
    db = empty_engine_db
    install(db, "0.9.0a5")
    seed(db.engine)
    before = contents(db.engine)

    with acting_as(SYSTEM_ACTOR):
        applied = apply_pending_migrations(db.engine)
    assert THROWAWAY in applied

    assert_kept(before, contents(db.engine))
    assert recognitions(db.engine) == []
    assert (
        ledger(db.engine)[migrations.BASELINE]
        == hashlib.sha256((SCHEMAS / "0.9.0a5" / f"{kind(db)}.sql").read_bytes()).hexdigest()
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
