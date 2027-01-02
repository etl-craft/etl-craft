# ETL Correctness Test Coverage (`test-etl-correctness`)

Mapping from every checklist row in `.agents/skills/test-etl-correctness/SKILL.md` to collected
warehouse tests (`sql_world`: DuckDB, PostgreSQL, Trino Iceberg, DuckDB Iceberg, plus cloud
acceptance where applicable).

## Values that look the same but are not

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. NULL vs empty string vs `'NULL'`: distinct hashes and merge rows | `tests/integration/warehouse/test_hash_contract.py::test_null_empty_and_separator_values_have_distinct_hashes`, `tests/integration/warehouse/test_hash_contract.py::test_golden_canonical_hash_and_session_timezone` | Compares hashes against independent Python UTF-8 MD5 oracle for NULL, `''`, and non-empty strings across every warehouse. |
| 2. Leading/trailing spaces and separator characters: distinct | `tests/integration/warehouse/test_hash_contract.py::test_null_empty_and_separator_values_have_distinct_hashes`, `tests/integration/warehouse/test_hash_contract.py::test_golden_canonical_hash_and_session_timezone` | Verifies length-prefixed encoding keeps `'a|b'+'c'` distinct from `'a'+'b|c'`. |
| 3. Unicode composed vs decomposed forms (`é` vs `e\u0301`): distinct hashes and merge update | `tests/integration/warehouse/test_hash_contract.py::test_unicode_composed_and_decomposed_have_distinct_hashes_and_update_on_merge` | Computes independent Python MD5 digests for `\u00e9` and `e\u0301`, checks warehouse hashes match both, and verifies `SCD1_MERGE` updates the row when the form changes. |
| 4. Numbers (`DECIMAL` scale, precision, floating refusal, typed casts) | `tests/integration/warehouse/test_hash_contract.py::test_golden_canonical_hash_and_session_timezone`, `tests/integration/warehouse/test_hash_contract.py::test_floating_compare_columns_are_refused_before_target_writes` | Checks canonical `DECIMAL` formatting (`12.3400`) against independent MD5 oracle and refuses floating-point compare columns. |
| 5. Timestamps across session time zones, naive UTC, DST transitions | `tests/integration/warehouse/test_hash_contract.py::test_golden_canonical_hash_and_session_timezone`, `tests/integration/warehouse/test_sql_watermarks.py::test_typed_watermarks` | Switches warehouse session time zone to `Asia/Kolkata` and asserts the canonical hash stays identical to the UTC oracle. |
| 6. Booleans and dates across dialects | `tests/integration/warehouse/test_hash_contract.py::test_golden_canonical_hash_and_session_timezone`, `tests/integration/warehouse/test_round_trips.py` | Verifies boolean (`false`) and date (`2020-01-02`) canonical encoding matches across DuckDB, PostgreSQL, Trino Iceberg, and DuckDB Iceberg. |

## Merges (SCD1, SCD2)

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. Insert, update, unchanged in one batch; only changed get new `EC_TASK_RUN_ID`/version; `rows_written` counts changes | `tests/integration/warehouse/test_sql_actions.py::test_scd1_merge_inserts_updates_and_leaves_unchanged_rows`, `tests/integration/warehouse/test_sql_actions.py::test_scd2_merge_keeps_history`, `tests/integration/warehouse/test_sql_actions.py::test_rows_written_counts_what_changed_not_what_the_target_holds` | Asserts whole-row business columns, `EC_TASK_RUN_ID`, SCD2 versions, and `rows_written` against expected tables. |
| 2. Duplicate keys fail unless dedupe order chooses; ties fail unless identical | `tests/integration/warehouse/test_sql_actions.py::test_duplicate_merge_keys_fail_unless_an_order_chooses`, `tests/integration/warehouse/test_sql_actions.py::test_ties_in_the_dedupe_order_are_refused_unless_the_rows_are_the_same` | Refuses duplicate keys without dedupe order and refuses differing tied rows while accepting identical ties. |
| 3. NULL key (and composite key with NULL part) refused before target changes | `tests/integration/warehouse/test_sql_actions.py::test_a_null_merge_key_is_refused_before_the_target_changes` | Asserts refusal before any target write and verifies existing target rows are untouched. |
| 4. SCD2: one current row per key, contiguous validity, soft-deleted key revives as new live version | `tests/integration/warehouse/test_scd_lifecycle.py::test_scd_lifecycle`, `tests/integration/warehouse/test_sql_actions.py::test_a_soft_deleted_scd2_key_gets_a_live_version` | Verifies `EC_ACTIVE_FLAG`, `EFFECTIVE_START_DATE`/`EFFECTIVE_END_DATE`, and revival of soft-deleted keys. |
| 5. Key deleted and re-inserted; key changes and changes back across runs | `tests/integration/warehouse/test_sql_actions.py::test_a_soft_deleted_key_comes_back_when_the_select_returns_it`, `tests/integration/warehouse/test_sql_actions.py::test_delete_rows_soft_and_hard`, `tests/integration/warehouse/test_scd_lifecycle.py::test_scd_lifecycle` | Exercises delete-then-revive and value change/revert lifecycles on SCD1 and SCD2. |
| 6. Protected (human-override) columns never overwritten; refused clearly where unsupported | `tests/integration/warehouse/test_scd_protection.py::test_value_locks_effective_hashes_provenance_and_unlock`, `tests/integration/warehouse/test_scd_protection.py::test_human_insert_row_lock_delete_revival_and_service_writer` | Asserts locked values survive ETL merges on every supported dialect and provenance/unlock transitions work cleanly. |
| 7. Rehash: after `etl-craft rehash`, unchanged merge writes nothing | `tests/integration/warehouse/test_hash_contract.py::test_rehash_upgrades_every_row_then_unchanged_merge_does_nothing` | Upgrades hash version 1 → 2 via `rehash` and asserts the following unchanged merge writes 0 rows. |

## Appends, replacements and EC_ROW_ID

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. Retried append replaces only its own batch (`EC_TASK_RUN_ID`), keeps other runs' rows | `tests/integration/warehouse/test_sql_appends.py::test_a_dropped_warehouse_connection_fails_retryable_and_the_retry_loads_once`, `tests/integration/warehouse/test_sql_appends.py::test_empty_retry_removes_its_old_batch` | Verifies retry replaces only its own `EC_TASK_RUN_ID` rows without disturbing prior runs. |
| 2. Replacement interrupted at each `sql.replace.*` fault point leaves old or new table whole | `tests/integration/warehouse/test_sql_replacement.py::test_replacement_faults_and_write_errors_retain_the_original`, `tests/integration/warehouse/test_sql_replacement.py::test_failed_restore_leaves_a_durable_backup` | Injects every replacement fault point and asserts original rows remain intact with no mixed or empty table. |
| 3. Concurrent writers get unique gap-tolerant `EC_ROW_ID`s; never reused after failure | `tests/integration/warehouse/test_sql_row_ids.py::test_concurrent_appends_keep_row_ids_unique_across_processes`, `tests/integration/warehouse/test_sql_row_ids.py::test_replace_then_append_never_reuses_an_id`, `tests/integration/warehouse/test_sql_row_ids.py::test_drop_and_recreate_never_reuse_an_id` | Runs concurrent append processes and drop/replace sequences asserting strictly monotonic, unique `EC_ROW_ID`s. |
| 4. Non-creating actions fail on missing target; only `CREATE_TABLE`/`SETUP_TABLE` create; `CREATE_VIEW` never creates a table | `tests/integration/warehouse/test_sql_actions.py::test_overwrite_table_needs_its_target_then_replaces_the_rows`, `tests/integration/warehouse/test_sql_actions.py::test_drop_table_needs_this_pipelines_create_table_to_have_run`, `tests/integration/warehouse/test_sql_views.py::test_create_view_never_replaces_a_table` | Asserts missing-target failures on write/drop actions and table-protection on `CREATE_VIEW`. |

## Rejects, watermarks and rules

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. Rows conserved: source = written + `<target>__rejects`, naming column and reason | `tests/integration/warehouse/test_sql_rejects.py::test_a_messy_merge_loads_its_good_rows_and_sets_the_rest_aside`, `tests/integration/warehouse/test_sql_rejects.py::test_appends_and_overwrites_set_aside_values_that_do_not_cast` | Asserts exact row conservation across target and `__rejects` plus column and reason strings. |
| 2. `REJECT_LIMIT` exceeded: no good rows load, bad rows still set aside (or skipped with `SKIP_REJECTS_OVER_LIMIT`) | `tests/integration/warehouse/test_sql_rejects.py::test_over_the_limit_the_most_common_reasons_are_named`, `tests/integration/warehouse/test_sql_rejects.py::test_skip_rejects_over_limit_writes_nothing_over_the_limit` | Verifies target receives 0 good rows when over limit and checks reject-table behavior with and without `SKIP_REJECTS_OVER_LIMIT`. |
| 3. Watermark committed with success, never on failure; retry reads same range; boundary read once | `tests/integration/warehouse/test_sql_watermarks.py::test_watermark_batches_and_retry`, `tests/integration/warehouse/test_sql_watermarks.py::test_backfill_does_not_advance_the_sql_watermark` | Tests incremental watermark advancement, failed-run rollback, retry idempotency, and boundary exclusivity. |
| 4. Business rule flags exact breaking rows recomputed from source | `tests/integration/warehouse/test_business_rules.py::test_rules_flag_breaking_rows_and_a_rerun_or_a_forced_run_clears_fixed_ones`, `tests/integration/warehouse/test_business_rules.py::test_only_the_active_version_of_a_versioned_table_is_judged` | Asserts exact flagged keys against expected breaking rows and verifies fixed rows clear on rerun. |

## Schema evolution

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. Added source column added with declared type; existing rows get NULL; untouched hashes unchanged | `tests/integration/warehouse/test_sql_evolution.py::test_evolution_retains_full_types_rows_and_keys`, `tests/integration/warehouse/test_sql_evolution.py::test_postgres_evolution_preserves_dependent_view_index_comments_and_row_ids`, `tests/integration/warehouse/test_sql_evolution.py::test_trino_evolution_preserves_partitioning_comments_and_snapshot_history` | Adds nullable source columns and asserts target schema, NULL fill on existing rows, and preserved row hashes/IDs. |
| 2. Dropped or retyped column fails naming column and both types before any write | `tests/integration/warehouse/test_sql_evolution.py::test_full_column_type_retains_modifiers_and_names_missing_column`, `tests/integration/warehouse/test_sql_actions.py::test_schema_checks_and_evolution` | Refuses missing/retyped columns before target mutation, naming column and expected/found types. |
