"""Packaged migrations after the 0.9.0 baseline are additive; none is exempt."""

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


def test_packaged_migrations_after_the_0_9_0_baseline_are_additive():
    from etl_craft.dialects.engine.compatibility import require_additive_migration
    from etl_craft.engine.migrations import ALPHA_MIGRATIONS, ENGINE, read_stream

    root = Path(__file__).parents[2]
    for dialect in ("postgres", "sqlite"):
        directory = root / f"src/etl_craft/dialects/engine/{dialect}/migrations"
        for migration in read_stream(ENGINE, directory, dialect).files:
            assert migration.version not in ALPHA_MIGRATIONS, (
                f"{migration.version}: an alpha migration name; the 0.9.0 schema.sql holds it"
            )
            assert not migration.markers, (
                f"{migration.version}: Python migration hooks are not additive"
            )
            require_additive_migration(migration.sql, dialect, migration.version)
