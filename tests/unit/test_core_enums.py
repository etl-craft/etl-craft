"""Closed values match the Engine DB, configuration and public comparison documents."""

import pytest

from etl_craft.core import enums, enums_access, enums_logs, enums_ui
from etl_craft.core.enums import RunStatus

pytestmark = pytest.mark.unit

EXPECTED = {
    enums.InputKind: {"setting", "column", "parameter", "CLI option"},
    enums.RuleFlagType: {"REJECT", "INCOMPLETE", "REPORT"},
    enums_ui.Theme: {"system", "light", "dark"},
    enums_ui.TimeDisplay: {"relative", "absolute"},
    enums_ui.Accents: {"on", "off"},
    enums_ui.SearchKind: {"PIPELINE", "TASK", "TABLE", "RUN"},
    enums_ui.AnnouncementLevel: {"INFO", "WARNING", "CRITICAL"},
    enums_logs.LogSeverity: {"ERROR", "WARNING", "INFO", "DEBUG", "UNKNOWN"},
    enums_logs.LogWindow: {"AFTER", "BEFORE", "AROUND", "TAIL"},
    enums_logs.RunLogCode: {
        "RUN_STARTED",
        "TASK_QUEUED",
        "TASK_RETRY_DUE",
        "TASK_ADMITTED",
        "TASK_STARTED",
        "TASK_CANCEL_REQUESTED",
        "TASK_CANCEL_ACKNOWLEDGED",
        "TASK_ENDED",
        "TASK_LOST",
        "TASK_SETTLED",
        "WAIT_OPENED",
        "GATE_DECIDED",
        "CONTROL_REQUESTED",
        "CONTROL_ACKNOWLEDGED",
        "CONTROL_COMPLETED",
        "INTERVENTION",
        "SLA_BREACHED",
        "SLA_MET",
        "RUN_ENDED",
    },
    enums.BusinessRuleLevel: {"ROW", "TABLE"},
    enums.PositionKind: {"OFFSET", "WATERMARK"},
    enums.ScriptKind: {"INGESTION", "UTILITY"},
    enums_access.EnvironmentType: {"DEV", "SIT", "UAT", "PROD", "SANDBOX", "CUSTOM"},
    enums_access.Governance: {"STRICT", "RELAXED"},
    enums_access.Permission: {"CAN_VIEW", "CAN_UPLOAD", "CAN_RUN", "CAN_MANAGE"},
    enums_access.AccessIntent: {"GRANT", "REVOKE"},
    enums_access.BindingScope: {"DEPLOYMENT", "ENVIRONMENT", "PROJECT"},
    enums_access.AccessChange: {"added", "changed permission", "revoked", "unchanged"},
    enums.IcebergMaintenance: {"expire_snapshots", "remove_orphan_files"},
    enums.ArchiveKind: {
        "TEXT",
        "INTEGER",
        "BOOLEAN",
        "TIMESTAMP",
        "DATE",
        "DECIMAL",
        "FLOAT",
        "JSON",
        "BINARY",
    },
    enums.ArchiveStep: {"LOGS", "DELETE"},
    enums.ManagedProvider: {"NONE", "SNOWFLAKE", "DATABRICKS"},
    enums.ItemAction: {"MARK", "RERUN", "CANCEL"},
    enums.ItemStatus: {
        "QUEUED",
        "RUNNING",
        "SUCCESS",
        "FAILED",
        "SKIPPED",
        "CANCEL_REQUESTED",
        "CANCELLED",
    },
    enums.CapacitySource: {"MEASURED", "DECLARED"},
    enums.TriggerMode: {"WAIT", "DETACH"},
    enums.TaskType: {"INGESTION", "ETL"},
    enums.FailureClass: {"TRANSIENT", "PERMANENT", "UNKNOWN"},
    enums.RetryOn: {"NONE", "TRANSIENT", "TRANSIENT_AND_UNKNOWN", "ANY"},
    enums.CatalogRunKind: {"SCHEDULED", "BACKFILL", "REPAIR", "OTHER"},
    enums.GapAttribute: {"object", "object kind", "column", "type", "nullability", "lineage"},
    enums.GapState: {
        "Deployed only",
        "Config only",
        "Type mismatch",
        "Nullability mismatch",
        "Object kind mismatch",
        "Lineage gap",
        "Matched",
        "Unchecked",
        "Unavailable",
        "Stale",
        "Not declared",
        "Expected before first deployment",
    },
    enums.NonBusinessDay: {"SKIP", "NEXT_BUSINESS_DAY"},
    enums.AutoRestartCondition: {"NONE", "SCHEDULE", "SUCCESS", "SKIPPED", "FAILURE", "ALWAYS"},
    enums.YesNo: {"Y", "N"},
    enums.RunStatus: {"QUEUED", "IN-PROGRESS", "SUCCESS", "FAILED", "SKIPPED", "CANCELLED"},
    enums.AttemptStatus: {
        "QUEUED",
        "CLAIMED",
        "RUNNING",
        "SUCCESS",
        "FAILED",
        "TIMED_OUT",
        "CANCELLED",
        "LOST",
        "HANDED_OFF",
    },
    enums.ControlAction: {
        "STOP",
        "ABORT",
        "RECOVER",
        "RESTART",
        "RUN_PAUSED",
        "PAUSE",
        "RESUME",
    },
    enums.Placement: {"ANYWHERE", "CONTROLLER_HOST"},
    enums.Audit: {"NONE", "REQUEST", "BY_ACTION"},
    enums.ConnectionUse: {"TASK", "PROBE", "HEALTH"},
    enums.ProcessRole: {"CONTROLLER", "UI", "RUN"},
    enums.ActionScope: {"deployment", "project", "pipeline"},
    enums.Transport: {"LOCAL", "HTTP"},
    enums.HttpMethod: {"GET", "POST"},
    enums.HttpScheme: {"http", "https"},
    enums.LineageDirection: {"BOTH", "UPSTREAM", "DOWNSTREAM"},
    enums.ActiveRuns: {"DRAIN", "FINISH"},
    enums.ResumeChoice: {"run-now", "catch-up", "wait"},
    enums.ControlStatus: {"REQUESTED", "ACKNOWLEDGED", "COMPLETED"},
    enums.EndingEvidenceKind: {"VERIFIED", "ATTESTED"},
    enums.ControlAcknowledgement: {"PROCESS", "QUERIES"},
    enums.TriggerKind: {
        "SCHEDULE",
        "MANUAL",
        "BACKFILL",
        "ORCHESTRATOR",
        "STAND_IN",
        "PIPELINE_TASK",
        "RESTART",
    },
    enums.ActorKind: {"USER", "SERVICE", "SYSTEM"},
    enums.TokenKind: {"SERVICE", "ACCESS", "REFRESH", "AGENT", "ATTEMPT"},
    enums.AccountKind: {"USER", "SERVICE"},
    enums.ActionOutcome: {"REQUESTED", "REFUSED", "SUCCESS", "FAILURE"},
    enums.ApiRole: {"viewer", "operator", "developer", "admin", "agent"},
    enums.SlaStatus: {"MET", "BREACHED"},
    enums.RefreshType: {"FULL", "INCREMENTAL"},
    enums.AlertTrigger: {
        "FAILURE",
        "SUCCESS",
        "COMPLETED_WITH_ERRORS",
        "SLA_BREACH",
        "LOST",
        "CONDITION",
    },
    enums.EdgeKind: {"SUCCESS", "FAILURE", "ALWAYS", "HAS_DATA", "CONDITION"},
    enums.Handler: {
        "FILE_VALIDATION",
        "PYTHON",
        "SQL",
        "SQL_SCRIPT",
        "BUSINESS_RULES",
        "ALERT",
        "EVENT_WAIT",
        "RUN_PIPELINE",
    },
    enums.OffsetType: {"NUMBER", "PARTITIONS", "TEXT", "TIMESTAMP"},
    enums.SqlAction: {
        "CREATE_TABLE",
        "SETUP_TABLE",
        "OVERWRITE_TABLE",
        "APPEND_TABLE",
        "SCD1_MERGE",
        "SCD2_MERGE",
        "DROP_TABLE",
        "DELETE_ROWS",
        "CREATE_VIEW",
    },
    enums.EmailTransport: {"SMTP", "SENDMAIL"},
    enums.TlsMode: {"NONE", "STARTTLS", "SSL"},
    enums.DeploymentTopology: {"LAPTOP", "CONTROLLER", "CONTROLLER_AGENTS"},
    enums.AuthMode: {"NONE", "PASSWORD", "TOKEN", "KEY_FILE", "OAUTH", "SSO", "STS"},
    enums.TableFormat: {"NATIVE", "ICEBERG"},
    enums.CloningScope: {"CFG", "AUD", "ALL", "NONE"},
    enums.SecretsSource: {"ENVIRONMENT", "FILE", "AWS_SECRETS_MANAGER", "VAULT"},
    enums.GateOutcome: {"SATISFIED", "UNSATISFIED", "BYPASSED", "WAIT"},
    enums.WaitKind: {"DEPENDENCY", "EVENT", "PIPELINE_RUN"},
    enums.InterventionAction: {
        "MARK",
        "NEW_RUN",
        "CANCEL",
        "REOPEN",
        "RESET",
        "GATE_BYPASS",
        "IGNORE_DEPENDENCIES",
        "RERUN",
        "PAUSE_ADMISSION",
        "PAUSE_APPLIED",
        "WINDOW_RELEASED",
    },
    enums.GatePolicy: {"ENFORCE", "WARN", "OFF"},
    enums.AgentStatus: {"ACTIVE", "DRAINING", "GONE"},
    enums.AgentCommand: {"DRAIN", "RESUME", "STOP"},
    enums.ObjectStoreAuth: {"KEYS", "DEFAULT"},
    enums.ObjectUrlStyle: {"PATH", "VIRTUAL"},
    enums.SlotKind: {"python", "warehouse"},
    enums.DatabricksQueryStatus: {
        "QUEUED",
        "STARTED",
        "COMPILING",
        "COMPILED",
        "RUNNING",
        "CANCELED",
        "FAILED",
        "FINISHED",
    },
    enums.AgentReport: {
        "ERASURE",
        "UPLOADS",
        "UPLOAD_VALIDATION",
        "EVENT_FILES",
        "EVENT_FILE_RESULT",
        "BUNDLE",
        "ITEMS",
        "ITEM_EVENT",
        "ITEM_PREPARE",
        "PROTECTION_READ",
        "PROTECTION_EVENT",
        "SCRATCH_LEFTOVERS",
        "SCRATCH_EVENT",
        "CANCEL",
        "EXITED",
        "START",
        "END",
        "STATE",
        "TARGET",
        "PUBLISH",
        "WATERMARK",
        "RULE_BEGIN",
        "RULE_KEYS",
        "RULE_END",
        "ALERT",
        "LOCK",
        "UNLOCK",
    },
    enums.ScratchEventKind: {"LEFT_BEHIND", "DROPPED"},
}


@pytest.mark.parametrize("enum", EXPECTED, ids=lambda enum: enum.__name__)
def test_enum_values_match_the_stored_values(enum):
    assert {member.value for member in enum} == EXPECTED[enum]


def test_every_enum_in_the_module_is_checked():
    defined = {
        obj
        for module in (enums, enums_access, enums_logs, enums_ui)
        for obj in vars(module).values()
        if isinstance(obj, type) and issubclass(obj, enums.StrEnum) and obj is not enums.StrEnum
    }
    # Action names grow with the action table, whose own test covers every member.
    assert defined - {enums.ActionName} == set(EXPECTED)


def test_members_compare_equal_to_the_raw_strings():
    assert RunStatus.IN_PROGRESS == "IN-PROGRESS"
    assert RunStatus("IN-PROGRESS") is RunStatus.IN_PROGRESS
    assert f"{RunStatus.IN_PROGRESS}" == "IN-PROGRESS"
    assert "SKIPPED" in enums.SETTLED_STATUSES


def test_status_groups():
    assert {
        RunStatus.SUCCESS,
        RunStatus.FAILED,
        RunStatus.SKIPPED,
        RunStatus.CANCELLED,
    } == enums.TERMINAL_STATUSES
    assert {RunStatus.SUCCESS, RunStatus.SKIPPED} == enums.SETTLED_STATUSES
    assert {
        RunStatus.SUCCESS,
        RunStatus.SKIPPED,
        RunStatus.IN_PROGRESS,
    } == enums.NOT_RETRYABLE_STATUSES
    assert enums.TERMINAL_STATUSES == enums.FINISHED_RUN_STATUSES


def test_a_failed_task_stays_retryable():
    assert RunStatus.FAILED in enums.TERMINAL_STATUSES
    assert RunStatus.FAILED not in enums.SETTLED_STATUSES
    assert RunStatus.FAILED not in enums.NOT_RETRYABLE_STATUSES


def test_settled_statuses_are_terminal_and_not_retryable():
    assert enums.SETTLED_STATUSES <= enums.TERMINAL_STATUSES
    assert enums.SETTLED_STATUSES <= enums.NOT_RETRYABLE_STATUSES
