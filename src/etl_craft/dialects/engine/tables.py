"""Own exactly the named package tables; other CFG_ tables belong to the team."""

from etl_craft.core.text import ENGINE_PREFIXES

CONFIG_TABLES = frozenset(
    {
        "CFG_POOLS",
        "CFG_PROJECTS",
        "CFG_PIPELINES",
        "CFG_PIPELINE_DEPENDENCIES",
        "CFG_TASKS",
        "CFG_TASK_DEPENDENCIES",
        "CFG_TASK_PARAMETERS",
        "CFG_BUSINESS_RULES",
        "CFG_ACCOUNTS",
        "CFG_GROUPS",
        "CFG_GROUP_MEMBERS",
        "CFG_ACCESS_GRANTS",
        "CFG_ROLES",
        "CFG_ROLE_ACTIONS",
        "CFG_API_TOKENS",
        "CFG_TABLES",
        "CFG_COLUMNS",
        "CFG_CALENDARS",
        "CFG_ALERT_CHANNELS",
        "CFG_CALENDAR_HOLIDAYS",
        "CFG_LOAD_RULES",
    }
)

HISTORYLESS_TABLES = frozenset({"CFG_API_TOKENS"})
"""Config tables that keep no history: a credential is its current row."""

AUDIT_TABLES = frozenset(
    {
        "AUD_MIGRATIONS",
        "AUD_RUN_PARAMETER_OVERRIDES",
        "AUD_ALERT_DELIVERIES",
        "SYS_AGENT_REQUEST_RECEIPTS",
        "SYS_HELD_POSITIONS",
        "AUD_SCRATCH_LEFTOVERS",
        "AUD_LOAD_RULE_COUNTS",
        "AUD_CFG_ALERT_CHANNELS_HISTORY",
        "AUD_UPLOADS",
        "AUD_SEED_LOADS",
        "AUD_PROTECTION_EVENTS",
        "AUD_ERASURE_SUBJECTS",
        "SYS_CLONE_TABLES",
        "SYS_CLONE_CHANGES",
        "AUD_PIPELINE_RUNS",
        "AUD_TASK_RUNS",
        "AUD_RUN_INTERVENTIONS",
        "AUD_PAUSES",
        "AUD_BUSINESS_RULE_RUNS",
        "AUD_BUSINESS_RULE_FLAGS",
        "SYS_TASK_OFFSETS",
        "SYS_SCHEDULE_CURSORS",
        "SYS_LINEAGE_CACHE",
        "AUD_LINEAGE_VERSIONS",
        "AUD_LINEAGE_VERSION_EDGES",
        "AUD_DOCS_PUBLICATIONS",
        "AUD_TASK_DOCUMENTATION_VERSIONS",
        "AUD_CONSUMED_RUNS",
        "AUD_TASK_ATTEMPTS",
        "SYS_RESOURCE_LOCKS",
        "SYS_AGENTS",
        "AUD_AGENT_COMMANDS",
        "SYS_ATTEMPT_LOG_CHUNKS",
        "AUD_GATE_DECISIONS",
        "AUD_ACTIONS",
        "AUD_CFG_POOLS_HISTORY",
        "AUD_CFG_PROJECTS_HISTORY",
        "AUD_CFG_PIPELINES_HISTORY",
        "AUD_CFG_PIPELINE_DEPENDENCIES_HISTORY",
        "AUD_CFG_TASKS_HISTORY",
        "AUD_CFG_TASK_DEPENDENCIES_HISTORY",
        "AUD_CFG_TASK_PARAMETERS_HISTORY",
        "AUD_CFG_BUSINESS_RULES_HISTORY",
        "SYS_TARGETS",
        "SYS_CONTROLLERS",
        "SYS_CONNECTION_RESERVATIONS",
        "SYS_PENDING_LOG_DELETIONS",
        "SYS_LAST_PURGES",
        "SYS_ENGINE_IDENTITY",
        "SYS_PENDING_ARCHIVES",
        "SYS_GATE_WAITS",
        "AUD_TASK_EVENTS",
        "AUD_TASK_ITEMS",
        "AUD_PROJECT_BUNDLES",
        "AUD_PIPELINE_REPARSES",
        "AUD_CONSUMED_FILES",
        "AUD_EVENT_FILE_DECISIONS",
        "AUD_CONSUMED_KEYS",
        "AUD_CFG_TABLES_HISTORY",
        "AUD_CFG_COLUMNS_HISTORY",
        "AUD_CFG_ACCOUNTS_HISTORY",
        "AUD_CFG_GROUPS_HISTORY",
        "AUD_CFG_GROUP_MEMBERS_HISTORY",
        "AUD_CFG_ACCESS_GRANTS_HISTORY",
        "AUD_CFG_ROLES_HISTORY",
        "AUD_CFG_ROLE_ACTIONS_HISTORY",
        "AUD_ATTEMPT_END_CHECKS",
        "AUD_CONTROL_REQUESTS",
        "AUD_METADATA_CHANGES",
        "SYS_TEAM_TABLES",
        "AUD_CFG_CALENDARS_HISTORY",
        "AUD_CFG_CALENDAR_HOLIDAYS_HISTORY",
        "AUD_CFG_LOAD_RULES_HISTORY",
        "AUD_ANNOUNCEMENTS",
    }
)


def team_config(table: str) -> bool:
    """Recognize a team table without inspecting its columns or values."""
    return table.upper().startswith("CFG_") and table.upper() not in CONFIG_TABLES


def retired_history(table: str) -> bool:
    """Recognize a historical team table name; callers verify its installed history guards."""
    name = table.upper()
    return name.startswith("AUD_CFG_") and name.endswith("_HISTORY") and name not in AUDIT_TABLES


def validate_audit_table(table: str, triggers: set[str]) -> None:
    """Refuse a new team audit table without mistaking retained history for team data."""
    from etl_craft.core.errors import MetadataError

    name = table.upper()
    if not name.startswith(ENGINE_PREFIXES) or name in AUDIT_TABLES:
        return
    known = {
        f"trg_actor_guard_{table.lower()}",
        f"trg_actor_guard_{table.lower()}_insert",
        f"trg_frozen_{table.lower()}_insert",
    }
    if retired_history(table) and known & triggers:
        return
    raise MetadataError(
        f"{table}: AUD_ and SYS_ are reserved for etl-craft's own tables; rename this team "
        "table before migrating"
    )
