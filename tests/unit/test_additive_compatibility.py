"""The stable baseline gates later SQL; no released 0.9 binary exists yet."""

from pathlib import Path

import pytest

from etl_craft.core.errors import MigrationError

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("dialect", ["postgres", "sqlite"])
@pytest.mark.parametrize(
    "sql",
    [
        "DROP TABLE EXAMPLE;",
        "-- etl-craft: rebuild-metadata\nCREATE TABLE EXAMPLE (ID INT);",
        "ALTER TABLE EXAMPLE RENAME TO REPLACEMENT;",
        "ALTER TABLE EXAMPLE DROP COLUMN VALUE;",
        "ALTER TABLE EXAMPLE ALTER COLUMN VALUE TYPE INTEGER;",
        "ALTER TABLE EXAMPLE ADD COLUMN VALUE TEXT NOT NULL;",
        "ALTER TABLE EXAMPLE ADD COLUMN VALUE SERIAL;",
        "ALTER TABLE EXAMPLE ADD COLUMN VALUE TEXT NOT NULL DEFAULT '';",
        "CREATE OR REPLACE TABLE EXAMPLE (ID INT);",
        "UPDATE EXAMPLE SET VALUE = 'changed';",
    ],
)
def test_non_additive_migration_is_refused(sql, dialect):
    from etl_craft.dialects.engine.compatibility import require_additive_migration

    with pytest.raises(MigrationError, match="non-additive migration"):
        require_additive_migration(sql, dialect, "future.sql")


@pytest.mark.parametrize("dialect", ["postgres", "sqlite"])
def test_new_table_nullable_column_and_index_are_additive(dialect):
    from etl_craft.dialects.engine.compatibility import require_additive_migration

    require_additive_migration(
        "CREATE TABLE NEW_TABLE (ID INT NOT NULL); "
        "ALTER TABLE NEW_TABLE ADD COLUMN VALUE TEXT; "
        "ALTER TABLE NEW_TABLE ADD COLUMN OTHER TEXT NULL; "
        "CREATE INDEX NEW_INDEX ON NEW_TABLE(VALUE);",
        dialect,
        "future.sql",
    )


# 0001 and 0002 re-express the 0.9.0a2 and 0.9.0a3 schema changes, a table rebuild and a CHECK
# swap, and shipped in 0.9.0a5. They are the only migrations exempt from the additive scan.
NOT_ADDITIVE = frozenset({"0001_erasure_write_action.sql", "0002_gate_wait_looks_by_kind.sql"})


def test_the_additive_exemption_is_exactly_the_alpha_schema_changes():
    from etl_craft.engine.published_alphas import PUBLISHED

    assert {name for state in PUBLISHED for name in state.contains} == NOT_ADDITIVE


def test_packaged_migrations_from_0_9_0a1_on_are_additive():
    from etl_craft.dialects.engine.compatibility import require_additive_migration
    from etl_craft.engine.migrations import ENGINE, read_stream

    root = Path(__file__).parents[2]
    for dialect in ("postgres", "sqlite"):
        directory = root / f"src/etl_craft/dialects/engine/{dialect}/migrations"
        files = read_stream(ENGINE, directory, dialect).files
        assert {migration.version for migration in files} >= NOT_ADDITIVE
        for migration in files:
            if migration.version in NOT_ADDITIVE:
                continue
            assert not migration.markers, (
                f"{migration.version}: Python migration hooks are not additive"
            )
            require_additive_migration(migration.sql, dialect, migration.version)
