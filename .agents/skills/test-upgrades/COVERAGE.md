# Upgrade Test Coverage (`test-upgrades`)

Mapping from every checklist row in `.agents/skills/test-upgrades/SKILL.md` to collected tests
on both SQLite and PostgreSQL Engine DBs.

## Engine DB

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. Columns match fresh `init-db` across every published schema | `tests/integration/engine/test_upgrade.py::test_a_published_engine_db_upgrades_in_place_to_a_fresh_install` | Loops over every version under `tests/fixtures/schemas/`, upgrades in place, and asserts exact table and column parity against a fresh `init-db`. |
| 2. Indexes, constraints, triggers and guards match fresh `init-db` | `tests/integration/engine/test_upgrade.py::test_a_published_engine_db_upgrades_in_place_to_a_fresh_install`, `tests/integration/engine/test_schema_and_migrations.py::test_the_backfill_check_has_one_name_on_every_dialect` | Compares indexes (including partial indexes), unique/check/FK constraints, and PostgreSQL triggers against a fresh `init-db`. |
| 3. Seeded real rows preserved across every released schema | `tests/integration/engine/test_upgrade.py::test_a_published_engine_db_upgrades_in_place_to_a_fresh_install`, `tests/integration/engine/test_upgrade.py::test_an_a2_engine_db_takes_the_a3_event_wait_limit`, `tests/integration/engine/test_upgrade.py::test_an_a5_engine_db_takes_a_later_migration_without_recognition` | Seeds representative `CFG_`, `AUD_`, and token rows into each released schema and asserts every row by named column after upgrade. |
| 4. Actor guards and audit-immutability hold after upgrade | `tests/integration/engine/test_upgrade.py::test_a_published_engine_db_upgrades_in_place_to_a_fresh_install`, `tests/integration/engine/test_actor_audit.py` | Verifies direct writes without an actor and updates to audit tables remain refused after migration. |
| 5. Released migration files are immutable (checksum checked before running) | `tests/integration/engine/test_schema_and_migrations.py::test_an_edited_applied_file_is_refused_before_anything_runs`, `tests/integration/engine/test_schema_and_migrations.py::test_a_missing_applied_file_is_refused` | Mutates or removes an applied migration file and asserts `MigrationError` before any SQL runs. |
| 6. Each migration runs in one transaction (failure rolls back with no ledger row) | `tests/integration/engine/test_schema_and_migrations.py::test_a_failing_file_rolls_back_with_its_record_and_stops_the_run`, `tests/integration/engine/test_schema_and_migrations.py::test_initialization_rolls_back_schema_and_ledger_when_recording_fails` | Injects a failing statement and asserts zero schema change and zero `SCHEMA_MIGRATIONS` row committed. |
| 7. Large tables / additive-only migration guard | `tests/integration/engine/test_upgrade.py::test_a_published_engine_db_upgrades_in_place_to_a_fresh_install`, `tests/unit/test_rolling_compatibility.py` | Enforces additive-only schema evolution (S7.G) so growing `AUD_` tables are never rewritten in place on upgrade. |

## Config files and `craft-connector.yml`

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. Project written for last release loads, or fails naming setting/column and new form | `tests/unit/test_rolling_compatibility.py::test_unknown_top_level_setting_names_binary_and_upgrade`, `tests/unit/test_rolling_compatibility.py::test_profiled_known_setting_names_its_registered_release`, `tests/unit/test_resources.py::test_deployment_profile_refusals_name_the_replacement` | Verifies every known setting carries its introduction release and retired/unknown settings fail naming the key and replacement. |
| 2. Every CSV config file applies with `deploy` after upgrade, or fails naming file, column and remedy | `tests/integration/engine/test_config_upload_examples.py`, `tests/integration/engine/test_config_upserts.py::test_partial_files_preserve_all_metadata`, `tests/unit/test_rolling_compatibility.py::test_unknown_csv_column_names_binary_input_and_upgrade` | Applies config CSVs in order on both Engine DBs and refuses unknown columns naming the file, column, and upgrade remedy. |
| 3. `docs/examples/` and `examples/demo/` load with today's code | `tests/unit/test_config_examples.py`, `tests/integration/engine/test_config_files.py` | Loads every example `craft-connector.yml` profile and `examples/demo/` configuration against today's loader. |

## Version mismatches

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. Process expecting other migrations than Engine DB refuses to start naming versions and remedy | `tests/integration/engine/test_upgrade.py::test_an_engine_db_matching_no_published_state_is_refused_unchanged`, `tests/integration/engine/test_schema_and_migrations.py::test_init_db_records_the_baseline_and_migrate_refuses_an_engine_db_without_it`, `tests/integration/engine/test_schema_and_migrations.py::test_a_missing_baseline_entry_stops_every_migration_check` | Verifies unmigrated or mismatched Engine DB schemas refuse startup naming the missing baseline/migrations and `etl-craft migrate`. |
| 2. Agent or `ui` copy of incompatible version refused naming both versions | `tests/unit/test_rolling_compatibility.py::test_peer_range_accepts_same_major_and_refuses_other_major`, `tests/unit/test_rolling_compatibility.py::test_agent_accepts_same_major_patch_and_minor` | Verifies same-major peer compatibility and refusal with both versions named across major boundaries. |
