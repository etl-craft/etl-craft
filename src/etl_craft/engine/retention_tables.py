"""Project-owned history with explicit retention queries; live state is never a candidate."""

from dataclasses import dataclass


@dataclass(frozen=True)
class HistoryTable:
    """The shared delete/count query pair and the configuration period that enables it."""

    table: str
    query: str
    period: str


AGENT_RECEIPTS = "SYS_AGENT_REQUEST_RECEIPTS"


TABLES = (
    HistoryTable("AUD_ALERT_DELIVERIES", "retention_aud_alert_deliveries", "run_history_days"),
    HistoryTable(
        "AUD_CFG_ALERT_CHANNELS_HISTORY",
        "retention_aud_cfg_alert_channels_history",
        "config_history_days",
    ),
    HistoryTable("AUD_PIPELINE_REPARSES", "retention_aud_pipeline_reparses", "config_history_days"),
    HistoryTable("SYS_GATE_WAITS", "retention_sys_gate_waits", "run_history_days"),
    HistoryTable("AUD_CONSUMED_RUNS", "retention_aud_consumed_runs", "consumption_days"),
    HistoryTable("AUD_GATE_DECISIONS", "retention_aud_gate_decisions", "consumption_days"),
    HistoryTable("AUD_RUN_INTERVENTIONS", "retention_aud_run_interventions", "interventions_days"),
    HistoryTable("AUD_PAUSES", "retention_aud_pauses", "interventions_days"),
    HistoryTable("AUD_ACTIONS", "retention_aud_actions", "run_history_days"),
    HistoryTable("AUD_CONTROL_REQUESTS", "retention_aud_control_requests", "run_history_days"),
    HistoryTable("AUD_TASK_ITEMS", "retention_aud_task_items", "run_history_days"),
    HistoryTable("SYS_HELD_POSITIONS", "retention_sys_held_positions", "run_history_days"),
    HistoryTable("AUD_SCRATCH_LEFTOVERS", "retention_aud_scratch_leftovers", "run_history_days"),
    HistoryTable("AUD_LOAD_RULE_COUNTS", "retention_aud_load_rule_counts", "run_history_days"),
    HistoryTable(
        "AUD_BUSINESS_RULE_FLAGS", "retention_aud_business_rule_flags", "run_history_days"
    ),
    HistoryTable("AUD_BUSINESS_RULE_RUNS", "retention_aud_business_rule_runs", "run_history_days"),
    HistoryTable("AUD_ATTEMPT_END_CHECKS", "retention_aud_attempt_end_checks", "run_history_days"),
    HistoryTable("AUD_TASK_ATTEMPTS", "retention_aud_task_attempts", "run_history_days"),
    HistoryTable("AUD_TASK_RUNS", "retention_aud_task_runs", "run_history_days"),
    HistoryTable("AUD_PIPELINE_RUNS", "retention_aud_pipeline_runs", "run_history_days"),
    HistoryTable(
        "AUD_CFG_BUSINESS_RULES_HISTORY",
        "retention_aud_cfg_business_rules_history",
        "config_history_days",
    ),
    HistoryTable(
        "AUD_CFG_LOAD_RULES_HISTORY",
        "retention_aud_cfg_load_rules_history",
        "config_history_days",
    ),
    HistoryTable(
        "AUD_CFG_COLUMNS_HISTORY", "retention_aud_cfg_columns_history", "config_history_days"
    ),
    HistoryTable(
        "AUD_CFG_PIPELINES_HISTORY", "retention_aud_cfg_pipelines_history", "config_history_days"
    ),
    HistoryTable(
        "AUD_CFG_PIPELINE_DEPENDENCIES_HISTORY",
        "retention_aud_cfg_pipeline_dependencies_history",
        "config_history_days",
    ),
    HistoryTable(
        "AUD_CFG_ACCESS_GRANTS_HISTORY",
        "retention_aud_cfg_access_grants_history",
        "config_history_days",
    ),
    HistoryTable(
        "AUD_CFG_PROJECTS_HISTORY", "retention_aud_cfg_projects_history", "config_history_days"
    ),
    HistoryTable(
        "AUD_CFG_TABLES_HISTORY", "retention_aud_cfg_tables_history", "config_history_days"
    ),
    HistoryTable("AUD_CFG_TASKS_HISTORY", "retention_aud_cfg_tasks_history", "config_history_days"),
    HistoryTable(
        "AUD_CFG_TASK_DEPENDENCIES_HISTORY",
        "retention_aud_cfg_task_dependencies_history",
        "config_history_days",
    ),
    HistoryTable(
        "AUD_CFG_TASK_PARAMETERS_HISTORY",
        "retention_aud_cfg_task_parameters_history",
        "config_history_days",
    ),
)
