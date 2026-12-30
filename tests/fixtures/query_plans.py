"""Explain the resolved query catalog with non-NULL, typed representative bindings."""

import json
import re
from datetime import UTC, datetime

from sqlalchemy import bindparam, text

from etl_craft.core.enums import ApiRole
from etl_craft.core.enums_access import Permission

UTILITIES = {
    "alert_delivery_ledger": "Union fragment tested through each query that scopes it.",
    "controller_listen": "LISTEN has no query plan.",
    "controller_unlisten": "UNLISTEN has no query plan.",
}
INTEGER_NAMES = frozenset(
    {
        "id",
        "count",
        "sequence",
        "offset",
        "length",
        "key",
        "high_water",
        "pipeline",
        "project",
        "target",
        "task",
        "version_number",
        "revision",
        "pid",
        "exit_code",
        "looks",
        "limit",
        "column_position",
        "current_only",
        "version",
    }
)
MOMENT = datetime(2026, 1, 1, tzinfo=UTC)
VALUES = {
    "credential_token_id": 1,
    "request_key": "request-1",
    "completed": True,
    "request_sha256": "a" * 64,
    "credential_sha256": "b" * 64,
    "retry_until": MOMENT,
    "ownership_cutoff": MOMENT,
    "url_secret": "PLAN_URL",
    "signing_secret": "PLAN_KEY",
    "recipients": None,
    "default_alert_on": "FAILURE",
    "channel_name": "channel_1",
    "selector": "FAILURE",
    "event_prefix": "task:1:channel:1:FAILURE:",
    "gate_before": MOMENT,
    "event_id": "plan-1",
    "trigger": "FAILURE",
    "attempt_number": 1,
    "status_code": 200,
    "error_class": "HTTPError",
    "source_task_id": 1,
    "source_attempt_id": 1,
    "request_digest": "a" * 64,
    "overrides": '{"load":{"INPUT_PARAMS":"{}"}}',
    "all_entries": False,
    "offset_position": 1,
    "rule_type": "REJECT",
    "duplicate_count": 0,
    "lock_owner": "plan-owner",
    "continuation": False,
    "events": json.dumps(
        [{"kind": "WRITE", "key_hash": "a" * 64, "columns": '["id"]', "hashes": "[null]"}]
    ),
    "action": "DROP",
    "subject_key": "private-test-value",
    "key_hmac": "a" * 64,
    "key_hashes": json.dumps(["a" * 64]),
    "key_check": "c" * 64,
    "after_ended": datetime(1970, 1, 1, tzinfo=UTC),
    "content_sha256": "a" * 64,
    "seed_load_id": "00000000-0000-0000-0000-000000000001",
    "error_message": "seed failure",
    "stored_name": "1-plan.csv",
    "location": "file:///archive/plan/1-plan.csv",
    "window_start": MOMENT,
    "locked": MOMENT,
    "window_end": MOMENT,
    "after_project": "",
    "project_limit": 25,
    "project_filter": 1,
    "audit_project_id": 1,
    "binding_project_id": 1,
    "settings": "{}",
    "ending_evidence": "VERIFIED",
    "checks": "[]",
    "instance_id": "query-plan-agent-instance",
    "attest_ended": False,
    "lock_key": 8241012,
    "batch_id": "batch",
    "body": "{}",
    "destination": "destination",
    "bundle_id": "a" * 64,
    "connections": "a" * 64,
    "approved": "Y",
    "use_bundles": False,
    "use_reparse": False,
    "reparse_required": False,
    "missing_only": False,
    "passed": True,
    "snapshot": "{}",
    "digests": '["' + "a" * 64 + '"]',
    "reparse_snapshot": "{}",
    "event_wait": False,
    "again": False,
    "manifest": "{}",
    "mirror_id": "plan-mirror",
    "row_key": "[1]",
    "signature": "schema",
    "version": "version",
    **dict.fromkeys(
        (
            "warehouse_limit",
            "local_cpu",
            "local_memory_mb",
            "local_slots",
            "python_slots",
            "warehouse_slots",
            "python_cpu",
            "warehouse_cpu",
            "python_memory_mb",
            "warehouse_memory_mb",
            "cpu_free",
            "memory_free_mb",
            "cpu_capacity",
            "memory_capacity_mb",
            "cpu",
            "memory_mb",
        ),
        1,
    ),
    "capacity_source": "MEASURED",
    "seconds": 60,
    "python_free": True,
    "warehouse_free": True,
    "report": "{}",
    "node_id": "node_1",
    "force": "N",
    "rerun": "N",
    "active": "Y",
    "active_flag": "Y",
    "backfill": "N",
    "full_refresh": "N",
    "full_refresh_plan": None,
    "peak_rss_bytes": 1024,
    "cpu_seconds": 0.25,
    "first_sequence": 1,
    "first_offset": 20,
    "first_line": 2,
    "last_sequence": 2,
    "last_offset": 40,
    "last_line": 3,
    "exclusive": "Y",
    "kind": "SYSTEM",
    "actor_kind": "SYSTEM",
    "requested_by_kind": "SYSTEM",
    "ended_by_kind": "SYSTEM",
    "status": "SUCCESS",
    "role": "operator",
    "grantee_role": ApiRole.VIEWER,
    "permission": Permission.CAN_VIEW,
    "action_name": "run",
    "environment": "CUSTOM",
    "max_running_tasks": 8,
    "schema_check_on_demand": "Y",
    "all": 0,
    "validation": False,
    "size_bytes": 1,
    "schema_check_schedule": "0 2 * * *",
    "retryable": True,
    "stopped": False,
    "overwrite": False,
    "forever": datetime(9999, 1, 1, tzinfo=UTC),
    "lease": MOMENT,
    "before": MOMENT,
    "deadline": MOMENT,
    "started": MOMENT,
    "ended": MOMENT,
    "now": MOMENT,
    "since": MOMENT,
    "aged_before": MOMENT,
    "run_date": MOMENT.date(),
    "date": MOMENT.date(),
    "cutoff": MOMENT,
    "create_date": MOMENT,
    "end_date": MOMENT,
    "updated_date": MOMENT,
    "arguments": "{}",
    "evidence": "{}",
    "entries": '[{"key":"one","report_id":"11111111-1111-1111-8111-111111111111"}]',
    "observations": "{}",
    "resources": '[{"lock_key": 1, "resource_name": "plan", "confirmed": null}]',
    "task_run_ids": "[1,2]",
    "attempt_ids": "[1,2]",
    "sso_group_ids": "[]",
    "code": "PLAN_1",
    "pipeline_code": "PLAN_1",
    "task_code": "task_1",
    "catalog": "",
    "catalog_name": "",
    "target_catalog_name": "",
    "project_only": True,
    "schema": "plan",
    "schema_name": "plan",
    "target_schema_name": "plan",
    "table": "table_1",
    "table_name": "table_1",
    "target_table_name": "table_1",
}


def bindings(sql, name=""):
    overrides = {
        "broken_inbound_start_conditions": {"project_id": 2},
        "broken_inbound_task_conditions": {"project_id": 2},
        "condition_edge_activate": {"task_dependency_id": 2, "active_flag": "N"},
        "condition_edge_insert": {
            "pipeline_id": 1,
            "task_id": 3,
            "depends_on_pipeline_id": 1,
            "depends_on_task_id": 1,
        },
        "condition_skips": {"run_id": 1, "result": "UNSATISFIED"},
        "condition_task_label": {"task_id": 1},
        "condition_pipeline_edge_activate": {"pipeline_dependency_id": 2, "active_flag": "N"},
        "condition_pipeline_edge_insert": {"pipeline_id": 2, "depends_on_pipeline_id": 1},
        "pipeline_run_facts": {"run_id": 1},
        "rename_start_conditions": {"pipeline_id": 1},
        "rename_start_condition_update": {"pipeline_id": 2, "rule": "PLAN_1.SUCCESS"},
        "task_run_facts": {"task_run_id": 1},
        "access_allowed": {"action": "run"},
        "access_list": {"project": "default"},
        "alert_channel_add": {"kind": "WEBHOOK"},
        "alert_channel_set": {"kind": "WEBHOOK"},
        "alert_delivery_insert": {
            "status": "SENDING",
            "actor_kind": "SYSTEM",
            "ending_snapshot": None,
        },
        "alert_delivery_history": {"pipeline_codes": ["PLAN_1"]},
        "window_reserve": {"high": MOMENT},
        "connection_reservation_insert": {
            "pool": 10,
            "sessions": 2,
            "tasks": 0,
            "backend": 1,
            "backend_started": MOMENT,
            "birth": 1.0,
            "expires": MOMENT,
        },
        "connection_reservation_heartbeat": {
            "expires": MOMENT,
            "backend": 1,
            "backend_started": MOMENT,
        },
        "last_complete_run": {"run_id": 1000000000, "tasks": 2},
        "latest_finished_pipeline_run": {"ended_by": MOMENT},
        "pipeline_run_history": {
            "before": 1000000000,
            "pipeline_ids": [1, 2],
            "status_filter": 1,
            "statuses": ["FAILED", "IN-PROGRESS"],
        },
        "history_cells": {"run_ids": [10, 20]},
        "run_times": {"run_ids": [10, 20]},
        "run_interventions": {"run_ids": [10, 20]},
        "task_run_history": {"before": 1000000000},
        "lineage_cache_edges": {"confirmed_keys": [(1, "plan")]},
        "clear_rule_results": {"keys": '["key_1"]'},
        "table_rule_result": {"passed": "Y"},
        "control_event_probes": {"keys": [1, 2]},
        "agent_list": {"statuses": ["ACTIVE", "DRAINING"]},
        "insert_task_documentation": {"version": 1},
        "save_target_hash_version": {"version": 1},
        "item_report": {"report_id": "plan-report"},
        "item_latest": {"key": "one"},
        "item_insert": {"key": "one", "number": 1, "report_id": "plan-report"},
        "event_consumed_keys": {"keys": ["key_1", "key_2"]},
        "monitor_runs": {"window_start": MOMENT},
        "monitor_schedule_keys": {"first_key": "schedule:" + MOMENT.isoformat()},
        "load_rule_counts_insert": {
            "column_name": "birth_date",
            "problem": "BAD_DATE",
            "action": "REJECT",
            "row_count": 1,
        },
    }.get(name, {})
    if name.startswith("protection_"):
        overrides |= {
            "target": '"warehouse"."plan"."table_1"',
            "cursor": 0,
            "page_size": 257,
            "request_id": "00000000-0000-0000-0000-000000000011",
            "current_request": "00000000-0000-0000-0000-000000000011",
            "key_hash": "a" * 64,
            "columns": '["id"]',
            "hashes": '["' + "b" * 64 + '"]',
            "kind": "KEY",
            "status": "PENDING",
            "recovering_attempt": 1,
            "upload_id": 1,
            "validator_id": 1,
            "pipeline_run_id": 1,
            "recovery_actor": "plan",
        }
        if name == "protection_insert":
            overrides |= {"status": "COMMITTED", "key_hash": None, "columns": "[]", "hashes": "[]"}
    parameters = text(sql).compile().params
    values = {}
    for name in parameters:
        if name in overrides:
            values[name] = overrides[name]
        elif name in VALUES:
            values[name] = VALUES[name]
        elif (
            name in INTEGER_NAMES
            or name.endswith(("_id", "_count", "_number", "_slots"))
            or name == "rows_written"
        ):
            values[name] = 1
        elif name.endswith("_at") or name in {"wait_until", "not_before"}:
            values[name] = MOMENT
        else:
            values[name] = "plan"
    statement = text("EXPLAIN (FORMAT JSON) " + sql)
    for name in re.findall(r"\bIN\s+:(\w+)", sql, re.I):
        statement = statement.bindparams(bindparam(name, expanding=True))
        values[name] = overrides.get(name, ["aud_task_attempts"] if name == "names" else [1, 2])
    return statement, values


def catalog_plans(conn, dialect):
    names = dialect.query_names() - UTILITIES.keys()
    for name in sorted(names):
        sql = (
            dialect.clone_statement("CFG_PIPELINES", ["PIPELINE_ID"]).text
            if name == "clone_project_scope"
            else dialect.query(name)
        )
        statement, values = bindings(sql, name)
        with conn.begin_nested():
            plan = conn.execute(statement, values).scalar_one()[0]["Plan"]
        yield name, plan


def full_scans(plan, partial_indexes=frozenset(), limited=False):
    """Find heap-wide reads and unbounded walks of whole indexes."""
    kind = plan["Node Type"]
    if kind == "Seq Scan" or (
        kind in {"Index Scan", "Index Only Scan"}
        and "Index Cond" not in plan
        and not limited
        and plan.get("Index Name") not in partial_indexes
    ):
        yield plan
    for child in plan.get("Plans", []):
        bounded = kind == "Limit" or (limited and kind in {"Result", "Subquery Scan"})
        yield from full_scans(child, partial_indexes, bounded)


REGISTRY = "Reads the agent registry: one row per agent token, bounded by the tokens issued."
FULL_READS = {
    ("condition_tasks", "cfg_pipelines"): "Parses every task condition in the selected project.",
    ("condition_edges", "cfg_pipelines"): "Compares all existing edges of the selected project.",
    (
        "condition_edges_elsewhere",
        "cfg_pipelines",
    ): "Detects cycles that traverse definitions of other projects.",
    ("rehash_tasks", "cfg_pipelines"): "Finds every active merge target in the selected project.",
    (
        "permission_effective",
        "cfg_pipelines",
    ): "Resolve applicable grants for every pipeline in the bounded selected project page.",
    (
        "permission_invalid",
        "cfg_pipelines",
    ): "Validate tag metadata before deciding visibility for the selected projects.",
    (
        "project_health",
        "cfg_pipelines",
    ): "Count visible pipelines in a bounded project page; run reads use status/end-date indexes.",
    (
        "reparse_direct_projects",
        "cfg_pipelines",
    ): "Relates committed direct edits to every configured pipeline's owning project.",
    (
        "reparse_doctor",
        "cfg_pipelines",
    ): "Lists refresh readiness for every pipeline in the selected project.",
    (
        "retention_aud_pipeline_reparses_count",
        "aud_pipeline_reparses",
    ): "Counts the complete eligible refresh category for an explicit retention snapshot.",
    (
        "retention_bundle_candidates_count",
        "aud_project_bundles",
    ): "Counts obsolete bundles for explicit retention; references use point reads.",
    ("metrics_runs", "cfg_pipelines"): "Groups current runs across all configured projects.",
    ("metrics_gates", "cfg_pipelines"): "Groups current waits across all configured projects.",
    (
        "audit_project_pipeline_ids",
        "cfg_pipelines",
    ): "Collects all project pipeline identities to filter retained audit history.",
    (
        "clone_project_scope",
        "cfg_pipelines",
    ): "Exports every pipeline in the selected project to the warehouse mirror.",
    (
        "clone_projects",
        "aud_project_bundles",
    ): "Enumerates every project whose current connection bundle was approved.",
    (
        "config_rows_pipelines",
        "cfg_pipelines",
    ): "Enumerates all configuration rows for plan, apply and export.",
    (
        "config_rows_tasks",
        "cfg_pipelines",
    ): "Enumerates all configuration rows for plan, apply and export.",
    (
        "config_rows_task_parameters",
        "cfg_pipelines",
    ): "Enumerates all configuration rows for plan, apply and export.",
    (
        "config_rows_task_dependency",
        "cfg_pipelines",
    ): "Enumerates all configuration rows for plan, apply and export.",
    (
        "config_rows_pipeline_dependency",
        "cfg_pipelines",
    ): "Enumerates all configuration rows for plan, apply and export.",
    (
        "config_rows_business_rules",
        "cfg_pipelines",
    ): "Enumerates all configuration rows for plan, apply and export.",
    ("agent_host_lock", "aud_agents"): REGISTRY,
    ("agent_list", "aud_agents"): REGISTRY,
    ("connection_budget_agents", "aud_agents"): REGISTRY,
    ("agent_usage", "aud_agents"): REGISTRY,
    ("placement_agents", "aud_agents"): REGISTRY,
    ("reconcile_attempts", "aud_agents"): REGISTRY,
    ("transition_expire_agents", "aud_agents"): REGISTRY,
    ("active_pipeline_codes", "cfg_pipelines"): "Enumerates every active pipeline definition.",
    (
        "active_pipeline_parameters",
        "cfg_pipelines",
    ): "Enumerates parameters across active pipelines.",
    ("active_pipelines", "cfg_pipelines"): "Loads every active pipeline definition.",
    (
        "pipeline_recent_runs",
        "cfg_pipelines",
    ): "Lists every active pipeline; each one's newest runs use its newest-first index range.",
    (
        "search_run_key",
        "cfg_pipelines",
    ): "Reads the project's pipelines; each one's run key is one unique-index probe.",
    (
        "insights_latest",
        "cfg_pipelines",
    ): "Reads the project's pipelines; each one's newest runs are one bounded start-date range.",
    (
        "catalog_pipeline_edges",
        "cfg_pipelines",
    ): "Enumerates pipeline definitions on both ends of the selected project's catalog edges.",
    (
        "active_schedule_definitions",
        "cfg_pipelines",
    ): "Lists schedules across all active pipelines.",
    (
        "condition_pipelines",
        "cfg_pipelines",
    ): "Reads active names to resolve conditions across projects.",
    (
        "condition_pipeline_edges",
        "cfg_pipelines",
    ): "Checks cycles across projects and retains local edge identities.",
    ("active_tasks", "cfg_pipelines"): "Lists tasks across all active pipelines.",
    ("pipeline_commit_positions", "cfg_pipelines"): "Validates every active pipeline's mode.",
    (
        "active_task_dependency_edges",
        "cfg_pipelines",
    ): "Builds the complete active dependency graph.",
    (
        "active_pipeline_dependency_edges",
        "cfg_pipelines",
    ): "Builds the complete active dependency graph.",
    ("catalog_interventions", "cfg_pipelines"): "Builds bounded history for every active pipeline.",
    ("catalog_tasks", "cfg_pipelines"): "Builds the catalog for every active pipeline.",
    (
        "catalog_definition_dependencies",
        "cfg_pipelines",
    ): "Enumerates the complete selected-project definition graph, including inactive tasks.",
    (
        "catalog_definition_parameters",
        "cfg_pipelines",
    ): "Reads every selected-project catalog definition, including inactive tasks and targets.",
    (
        "catalog_task_runs",
        "cfg_pipelines",
    ): "Builds bounded task history for every active pipeline.",
    ("catalog_pipeline_runs", "cfg_pipelines"): "Builds bounded history for every active pipeline.",
    (
        "catalog_metadata_versions",
        "cfg_pipelines",
    ): "Reports current versions for every catalog pipeline.",
    ("catalog_pipelines", "cfg_pipelines"): "Lists every active pipeline in the catalog.",
    (
        "catalog_consumption",
        "cfg_pipelines",
    ): "Explains bounded history across all active pipelines.",
    ("catalog_rules", "cfg_pipelines"): "Lists rules across all active pipelines.",
    ("catalog_lineage_cache", "cfg_pipelines"): "Builds complete active-pipeline lineage.",
    ("controller_active_runs", "cfg_pipelines"): "Finds active definitions for the working set.",
    ("controller_schedules", "cfg_pipelines"): "Checks the schedule of every active pipeline.",
    ("monitor_runs", "cfg_pipelines"): "Names the pipeline of each active or recently ended run.",
    (
        "controller_restarts",
        "cfg_pipelines",
    ): "Checks the restart condition of every active pipeline.",
    ("permission_pipelines", "cfg_pipelines"): "Lists all pipelines for permission evaluation.",
    ("sql_tasks", "cfg_pipelines"): "Validates SQL tasks across all active pipelines.",
    ("catalog_lineage_cache", "aud_column_lineage"): "Loads the complete current lineage cache.",
}

FULL_READS.update(
    {
        (
            "team_tables",
            "aud_team_tables",
        ): "Lists every claimed team table once for doctor's unowned-table check.",
        (
            "monitor_schedule_keys",
            "aud_schedule_cursors",
        ): "Reads each schedule's cursor: one row per pipeline, not growing with runs.",
        (
            "clone_forget_changes",
            "aud_clone_state",
        ): "Finds abandoned mirrors once a day: one row per mirror, not growing with runs.",
        (
            "clone_forget_changes",
            "aud_clone_changes",
        ): "Deletes everything recorded for abandoned mirrors, once a day.",
    }
)

# Exact dry-run counts visit the complete eligible category during explicit maintenance.
FULL_READS.update(
    {
        (
            "retention_aud_gate_waits_count",
            "aud_gate_waits",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_dependency_consumption_count",
            "aud_dependency_consumption",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_gate_decisions_count",
            "aud_gate_decisions",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_run_interventions_count",
            "aud_run_interventions",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_pipeline_pauses_count",
            "aud_pipeline_pauses",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_actions_count",
            "aud_actions",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_control_requests_count",
            "aud_control_requests",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_task_items_count",
            "aud_task_items",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_held_positions_count",
            "aud_held_positions",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_scratch_leftovers_count",
            "aud_scratch_leftovers",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_business_rules_results_count",
            "aud_business_rules_results",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_business_rules_run_log_count",
            "aud_business_rules_run_log",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_attempt_acknowledgements_count",
            "aud_attempt_acknowledgements",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_task_attempts_count",
            "aud_task_attempts",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_load_rule_counts_count",
            "aud_load_rule_counts",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_task_run_log_count",
            "aud_task_run_log",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_pipelines_run_log_count",
            "aud_pipelines_run_log",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_cfg_business_rules_history_count",
            "aud_cfg_business_rules_history",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_cfg_columns_history_count",
            "aud_cfg_columns_history",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_cfg_pipelines_history_count",
            "aud_cfg_pipelines_history",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_cfg_pipeline_dependency_history_count",
            "aud_cfg_pipeline_dependency_history",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_cfg_access_bindings_history_count",
            "aud_cfg_access_bindings_history",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_cfg_projects_history_count",
            "aud_cfg_projects_history",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_cfg_tables_history_count",
            "aud_cfg_tables_history",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_cfg_tasks_history_count",
            "aud_cfg_tasks_history",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_cfg_task_dependency_history_count",
            "aud_cfg_task_dependency_history",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_cfg_task_parameters_history_count",
            "aud_cfg_task_parameters_history",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_aud_cfg_load_rules_history_count",
            "aud_cfg_load_rules_history",
        ): "Counts all eligible rows for the explicit retention snapshot.",
        (
            "retention_logs_count",
            "aud_task_attempts",
        ): "Counts all eligible attempt logs for explicit retention.",
        (
            "retention_tick",
            "aud_retention_ticks",
        ): "One daily completion cursor per project, independent of run volume.",
    }
)

FULL_READS.update(
    {
        ("api_attempt", "aud_engine_identity"): "One deployment identity.",
        ("operation_attempts", "aud_engine_identity"): "One deployment identity.",
        (
            "archive_origin",
            "aud_engine_identity",
        ): "One deployment identity, independent of history volume.",
        ("archive_pending", "aud_retention_archives"): "At most one pending snapshot per project.",
        ("archive_finish", "aud_retention_archives"): "At most one pending snapshot per project.",
    }
)
