-- Agents use PostgreSQL; SQLite can read the migrated receipt catalog.
SELECT :lock_key AS locked
