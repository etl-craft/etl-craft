# Chaos and Recovery Test Coverage (`test-chaos-recovery`)

Mapping from every checklist row in `.agents/skills/test-chaos-recovery/SKILL.md` to collected
real-process and real-service chaos/recovery tests.

## Process loss at every commit point

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. `:kill` at commit/fault points: attempt becomes `LOST` and retries once, or already committed and not re-run | `tests/integration/execution/test_chaos.py::test_parent_hard_exit_at_startup_reconciles_before_retry`, `tests/integration/execution/test_cli_lifecycle.py::test_a_fault_after_binding_records_failure_and_allows_retry`, `tests/integration/execution/test_gate_decisions.py::test_attempt_success_offset_and_consumption_roll_back_together`, `tests/integration/execution/test_gate_decisions.py::test_run_ending_and_consumption_roll_back_together`, `tests/integration/warehouse/test_sql_merge_crashes.py::test_killed_merge_converges_without_lost_or_doubled_rows`, `tests/integration/warehouse/test_landing_crashes.py::test_killed_landing_retries_once_and_preserves_other_items`, `tests/integration/engine/test_warehouse_retention_crashes.py::test_killed_reject_cleanup_recovers_and_retains_its_admitted_counts` | Exercises `:kill` (exit 137) and raised fault points across startup, attempt commit, pipeline commit, SCD1/SCD2 merge, landing, and retention boundaries, asserting convergence with no lost or doubled rows. |
| 2. Two-commit paths carry named `fault_point()` guards | `tests/unit/test_core_faults.py`, `tests/integration/warehouse/test_sql_merge_crashes.py::test_killed_merge_converges_without_lost_or_doubled_rows`, `tests/integration/warehouse/test_sql_replacement.py::test_replacement_faults_and_write_errors_retain_the_original` | Confirms `sql.scd1.*`, `sql.scd2.*`, `sql.replace.*`, `sql.append.*`, `landing.*`, `protection.*`, `upload.*`, `attempt.*`, and `pipeline.*` fault points cover two-commit writes. |
| 3. Child and grandchild processes stopped on supervisor kill; orphan never writes after `LOST` | `tests/integration/execution/test_cli_lifecycle.py::test_signal_stops_the_real_cli_child_and_grandchild`, `tests/integration/execution/test_leases.py::test_parent_sigkill_reconciles_and_retries_real_child`, `tests/integration/api/test_agent_process.py::test_a_lost_agent_stops_its_writer_before_a_second_holder` | Kills real supervisor/child/grandchild processes and asserts process-group teardown plus fencing before a second holder runs. |
| 4. Controller killed mid-tick, mid-schedule creation, mid-finalization: next leader finishes once | `tests/integration/controller/test_server.py::test_killed_server_reconciles_before_retrying_exact_task_run`, `tests/integration/controller/test_schedules.py::test_three_missed_ticks_keep_two_and_leave_no_row_for_the_third_across_restarts`, `tests/integration/controller/test_restart_acceptance.py::test_two_controllers_race_to_one_restart_key_and_one_audit_record` | Kills a real controller process and verifies the replacement leader reconciles and completes admitted work once. |

## Engine DB outages

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. Outage during admission/start/end/finalization ridden out within `Engine_db_outage_seconds`; fails naming outage past budget | `tests/integration/controller/test_server.py::test_server_and_its_attempt_ride_out_an_engine_db_outage`, `tests/integration/controller/test_server.py::test_an_outage_longer_than_its_budget_stops_the_server_naming_the_setting`, `tests/integration/execution/test_chaos.py::test_postgres_outage_fences_the_supervisor_and_recovers`, `tests/unit/test_engine_db_outage.py::test_a_reached_database_is_waited_for_until_it_answers` | Exercises real PostgreSQL outage recovery within budget and clean shutdown naming `Engine_db_outage_seconds` past budget. |
| 2. Failover dropping leadership session: controller retakes leadership or stops; never two leaders | `tests/integration/controller/test_server.py::test_a_leader_whose_connection_dropped_takes_its_lock_again`, `tests/integration/controller/test_server.py::test_a_leader_whose_lock_was_taken_meanwhile_stops`, `tests/integration/controller/test_server.py::test_only_one_leader_and_session_release_not_history_controls_restart` | Simulates session drop and leadership contention, proving mutual exclusion of controller leaders. |
| 3. Lost acknowledgement after commit: retry recognises committed state instead of duplicating work | `tests/integration/execution/test_runner.py::test_recording_an_outcome_survives_a_dropped_connection`, `tests/integration/api/test_agent_api.py::test_lost_claim_response_replays_one_attempt_and_rejects_changed_request`, `tests/integration/execution/test_gate_decisions.py::test_a_child_crashing_after_commit_keeps_the_complete_success` | Drops connection / kills after commit and asserts retry/replay recognises the committed outcome without re-running. |

## Warehouse and network

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. Dropped connection mid-statement classifies retryable; retry leaves target as if run once | `tests/integration/warehouse/test_retry_classification.py::test_dropped_connection_is_retried_and_succeeds`, `tests/integration/warehouse/test_sql_appends.py::test_a_dropped_warehouse_connection_fails_retryable_and_the_retry_loads_once`, `tests/integration/warehouse/test_sql_replacement.py::test_replacement_faults_and_write_errors_retain_the_original` | Drops warehouse connection mid-statement and verifies retryable classification plus exact once-only target convergence. |
| 2. Query timeout, DNS failure and refused connection each name profile and host | `tests/unit/test_driver_failure_classes.py::test_an_unreachable_api_is_transient_even_for_a_script`, `tests/integration/engine/test_doctor_setup.py::test_an_engine_db_that_cannot_be_reached_is_one_failed_check`, `tests/integration/engine/test_dialects.py::test_a_wrong_password_fails_when_connecting` | Verifies network/timeout/refused failures classify cleanly and name the profile, host, and remedy. |

## Local resources

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. Full disk or unwritable `logs/` or `uploads/` directory refused before attempt starts, naming path | `tests/integration/execution/test_runner.py::test_a_log_disk_without_room_fails_the_attempt_before_its_process_starts`, `tests/unit/test_log_folder.py::test_a_folder_this_user_cannot_write_is_refused_with_the_remedy`, `tests/unit/test_log_folder.py::test_a_folder_that_cannot_be_created_is_named` | Asserts pre-start refusal naming the path with zero partial writes when disk space or write permissions are missing. |
| 2. Port in use or second server on host refused at start, naming it | `tests/integration/api/test_api.py::test_server_refuses_an_api_address_in_use_before_taking_leadership`, `tests/integration/controller/test_server.py::test_server_picks_up_cli_run_and_second_server_is_refused` | Binds the port / starts a first server and asserts the second server refuses cleanly before taking leadership. |

## Time and duplication

| Row | Tests | Why it proves the property |
|---|---|---|
| 1. Clock skew between processes does not change lease outcomes (Engine DB clock) | `tests/integration/api/test_agent_api.py::test_agent_start_returns_the_exact_recorded_microsecond_clock`, `tests/integration/api/test_agent_api.py::test_expired_lease_cannot_be_renewed_or_report_success` | Proves lease deadlines and expiry checks use the Engine DB clock rather than local process wall clocks. |
| 2. Duplicate task delivery runs one attempt | `tests/integration/execution/test_chaos.py::test_duplicate_task_delivery_executes_one_attempt`, `tests/integration/execution/test_local_pool.py::test_an_attempt_submitted_twice_runs_once_and_unknown_handles_say_so` | Submits the same task twice concurrently and asserts exactly one attempt executes. |
| 3. Downtime across schedules and DST change: bounded catch-up on right logical dates | `tests/unit/test_cron.py::test_next_tick`, `tests/integration/controller/test_schedules.py::test_three_missed_ticks_keep_two_and_leave_no_row_for_the_third_across_restarts`, `tests/integration/controller/test_schedules.py::test_no_catchup_keeps_latest_tick_and_logical_date_uses_schedule_timezone` | Verifies DST transitions and bounded catch-up across restarts on exact schedule-timezone logical dates. |
