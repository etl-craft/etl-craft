"""Declarative registry of every built-in task parameter across all handlers."""

from __future__ import annotations

from etl_craft.core.alerts import AlertTrigger
from etl_craft.core.enums import (
    Handler,
    OffsetType,
    RetryOn,
    ScriptKind,
    SqlAction,
    TableFormat,
    TriggerMode,
)
from etl_craft.core.enums_positions import RunFilter
from etl_craft.core.enums_uploads import UploadFormat
from etl_craft.core.task_parameters import ALL_HANDLERS, ParameterSpec, ParamType

# Common parameters (every handler)
POOL_SPEC = ParameterSpec[str](
    name="POOL",
    value_type=ParamType.STRING,
    handlers=ALL_HANDLERS,
    description="Target agent pool name for task placement.",
    config_default="Placement.Default_pool",
)
CPU_REQUEST_SPEC = ParameterSpec[int](
    name="CPU_REQUEST",
    value_type=ParamType.INT,
    handlers=ALL_HANDLERS,
    description="Requested CPU cores for task placement.",
    config_default="TASK_COST",
    min_value=1,
)
MEMORY_REQUEST_MB_SPEC = ParameterSpec[int](
    name="MEMORY_REQUEST_MB",
    value_type=ParamType.INT,
    handlers=ALL_HANDLERS,
    description="Requested memory in MiB for task placement.",
    config_default="TASK_COST",
    min_value=1,
)
TASK_TIMEOUT_SECONDS_SPEC = ParameterSpec[int](
    name="TASK_TIMEOUT_SECONDS",
    value_type=ParamType.INT,
    handlers=ALL_HANDLERS,
    description="Per-attempt time limit in seconds (0 disables the limit).",
    config_default="Orchestration.Task_timeout_seconds",
    min_value=0,
)
DOCUMENTATION_SPEC = ParameterSpec[str](
    name="DOCUMENTATION",
    value_type=ParamType.STRING,
    handlers=ALL_HANDLERS,
    description="Human-readable task documentation shown in the catalog.",
)
FAIL_PIPELINE_IF_FAILED_SPEC = ParameterSpec[bool](
    name="FAIL_PIPELINE_IF_FAILED",
    value_type=ParamType.YES_NO,
    handlers=ALL_HANDLERS,
    description="Whether a task failure fails the containing pipeline run.",
    default=True,
    allowed=("Y", "N"),
)
FAIL_PIPELINE_IF_NOT_RUN_SPEC = ParameterSpec[bool](
    name="FAIL_PIPELINE_IF_NOT_RUN",
    value_type=ParamType.YES_NO,
    handlers=ALL_HANDLERS,
    description="Whether a skipped task fails the containing pipeline run.",
    default=False,
    allowed=("Y", "N"),
)
RETRIES_SPEC = ParameterSpec[int](
    name="RETRIES",
    value_type=ParamType.INT,
    handlers=ALL_HANDLERS,
    description="Maximum automatic retry attempts after a retryable failure.",
    config_default="Orchestration.Retries",
    min_value=0,
)
RETRY_DELAY_SECONDS_SPEC = ParameterSpec[int](
    name="RETRY_DELAY_SECONDS",
    value_type=ParamType.INT,
    handlers=ALL_HANDLERS,
    description="Initial delay in seconds before the first automatic retry.",
    default=60,
    min_value=0,
)
RETRY_BACKOFF_SPEC = ParameterSpec[float](
    name="RETRY_BACKOFF",
    value_type=ParamType.FLOAT,
    handlers=ALL_HANDLERS,
    description="Exponential backoff multiplier applied between automatic retries.",
    default=2.0,
    min_value=1.0,
)
RETRY_ON_SPEC = ParameterSpec[RetryOn](
    name="RETRY_ON",
    value_type=ParamType.ENUM,
    handlers=ALL_HANDLERS,
    description="Failure-class policy governing automatic retries.",
    config_default="Orchestration.Retry_on",
    handler_defaults={Handler.SQL_SCRIPT: RetryOn.NONE},
    script_kind_defaults={(Handler.PYTHON, ScriptKind.UTILITY): RetryOn.NONE},
    allowed=tuple(RetryOn),
)

# Shared script / handler parameters
SCRIPT_FILE_SPEC = ParameterSpec[str](
    name="SCRIPT_FILE",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.SQL, Handler.SQL_SCRIPT, Handler.PYTHON, Handler.FILE_VALIDATION}),
    description="Relative path to the SQL or Python script file inside the project.",
)
INPUT_PARAMS_SPEC = ParameterSpec[str](
    name="INPUT_PARAMS",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.SQL_SCRIPT, Handler.PYTHON, Handler.FILE_VALIDATION}),
    description="JSON object of bound input parameters passed to the script.",
)

# SQL handler parameters
SQL_ACTION_SPEC = ParameterSpec[SqlAction](
    name="SQL_ACTION",
    value_type=ParamType.ENUM,
    handlers=frozenset({Handler.SQL}),
    description="Managed SQL write action owned by the engine.",
    allowed=tuple(SqlAction),
)
TARGET_OBJECT_SPEC = ParameterSpec[str](
    name="TARGET_OBJECT",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.SQL}),
    description="Qualified or schema.table warehouse target object.",
)
SELECT_QUERY_SPEC = ParameterSpec[str](
    name="SELECT_QUERY",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.SQL}),
    description="Inline read-only SELECT statement supplying rows to the SQL action.",
)
PIPELINE_RUN_ID_SUBSTITUTION_SPEC = ParameterSpec[bool](
    name="PIPELINE_RUN_ID_SUBSTITUTION",
    value_type=ParamType.BOOL,
    handlers=frozenset({Handler.SQL}),
    description="Replace $$pipeline_run_id tokens in the SELECT.",
    default=False,
    allowed=("true", "false"),
)
PIPELINE_ID_SUBSTITUTION_SPEC = ParameterSpec[bool](
    name="PIPELINE_ID_SUBSTITUTION",
    value_type=ParamType.BOOL,
    handlers=frozenset({Handler.SQL}),
    description="Replace $$pipeline_id tokens in the SELECT.",
    default=False,
    allowed=("true", "false"),
)
TASK_RUN_ID_SUBSTITUTION_SPEC = ParameterSpec[bool](
    name="TASK_RUN_ID_SUBSTITUTION",
    value_type=ParamType.BOOL,
    handlers=frozenset({Handler.SQL}),
    description="Replace $$task_run_id tokens in the SELECT.",
    default=False,
    allowed=("true", "false"),
)
PIPELINE_RUN_ID_FILTER_SPEC = ParameterSpec[RunFilter](
    name="PIPELINE_RUN_ID_FILTER",
    value_type=ParamType.ENUM,
    handlers=frozenset({Handler.SQL, Handler.BUSINESS_RULES}),
    description="Which runs' rows $$pipeline_run_id_filter selects in the SELECT, or the rules "
    "check: this run's (true), or those of every run since the last successful one.",
    default=RunFilter.NONE,
    handler_defaults={Handler.BUSINESS_RULES: RunFilter.THIS_RUN},
    allowed=tuple(RunFilter),
    handler_allowed={
        Handler.BUSINESS_RULES: (RunFilter.THIS_RUN, RunFilter.SINCE_LAST_SUCCESS),
    },
)
RUN_DATE_SUBSTITUTION_SPEC = ParameterSpec[bool](
    name="RUN_DATE_SUBSTITUTION",
    value_type=ParamType.BOOL,
    handlers=frozenset({Handler.SQL}),
    description="Replace $$run_date tokens in the SELECT.",
    default=False,
    allowed=("true", "false"),
)
MERGE_KEY_SPEC = ParameterSpec[tuple[str, ...]](
    name="MERGE_KEY",
    value_type=ParamType.LIST,
    handlers=frozenset({Handler.SQL}),
    description="Pipe-separated business key columns for SCD1_MERGE, SCD2_MERGE, or DELETE_ROWS.",
)
MERGE_COMPARE_COLUMNS_SPEC = ParameterSpec[tuple[str, ...]](
    name="MERGE_COMPARE_COLUMNS",
    value_type=ParamType.LIST,
    handlers=frozenset({Handler.SQL}),
    description="Pipe-separated attribute columns compared for changes in SCD merges.",
)
MERGE_DEDUPE_ORDER_SPEC = ParameterSpec[str](
    name="MERGE_DEDUPE_ORDER",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.SQL}),
    description="ORDER BY expression picking the winning row among duplicate MERGE_KEYs.",
)
SETUP_FOR_SPEC = ParameterSpec[SqlAction](
    name="SETUP_FOR",
    value_type=ParamType.ENUM,
    handlers=frozenset({Handler.SQL}),
    description="Managed action whose audit columns SETUP_TABLE prepares.",
    allowed=tuple(SqlAction),
)
TABLE_FORMAT_SPEC = ParameterSpec[TableFormat](
    name="TABLE_FORMAT",
    value_type=ParamType.ENUM,
    handlers=frozenset({Handler.SQL}),
    description="Warehouse table storage format override.",
    allowed=tuple(TableFormat),
)
REJECT_LIMIT_SPEC = ParameterSpec[str](
    name="REJECT_LIMIT",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.SQL}),
    description="Maximum rejected rows (count or percentage) before failing the task.",
)
WATERMARK_COLUMN_SPEC = ParameterSpec[str](
    name="WATERMARK_COLUMN",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.SQL}),
    description="Source timestamp or integer column tracked as the incremental watermark.",
)
WATERMARK_TYPE_SPEC = ParameterSpec[OffsetType](
    name="WATERMARK_TYPE",
    value_type=ParamType.ENUM,
    handlers=frozenset({Handler.SQL}),
    description="Datatype of WATERMARK_COLUMN.",
    allowed=tuple(OffsetType),
)
WATERMARK_START_SPEC = ParameterSpec[str](
    name="WATERMARK_START",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.SQL}),
    description="Initial lower bound used before any watermark checkpoint is recorded.",
)
WATERMARK_SOURCE_PIPELINES_SPEC = ParameterSpec[tuple[str, ...]](
    name="WATERMARK_SOURCE_PIPELINES",
    value_type=ParamType.LIST,
    handlers=frozenset({Handler.SQL}),
    description="Pipe-separated upstream pipelines bounding the watermark window.",
)
SCHEMA_EVOLUTION_SPEC = ParameterSpec[bool](
    name="SCHEMA_EVOLUTION",
    value_type=ParamType.BOOL,
    handlers=frozenset({Handler.SQL}),
    description="Allow additive nullable columns on APPEND_TABLE, SCD1_MERGE, or SCD2_MERGE.",
    default=False,
    allowed=("true", "false"),
)
ALLOW_EMPTY_SPEC = ParameterSpec[bool](
    name="ALLOW_EMPTY",
    value_type=ParamType.BOOL,
    handlers=frozenset({Handler.SQL}),
    description="Allow an empty SELECT without failing (default true).",
    default=True,
    allowed=("true", "false"),
)
PRESERVE_TARGET_SPEC = ParameterSpec[bool](
    name="PRESERVE_TARGET",
    value_type=ParamType.BOOL,
    handlers=frozenset({Handler.SQL}),
    description="Keep existing target rows when OVERWRITE_TABLE receives an empty SELECT.",
    default=False,
    allowed=("true", "false"),
)
HARD_DELETE_SPEC = ParameterSpec[bool](
    name="HARD_DELETE",
    value_type=ParamType.BOOL,
    handlers=frozenset({Handler.SQL}),
    description="Physically delete rows in DELETE_ROWS instead of setting DELETE_FLAG='Y'.",
    default=False,
    allowed=("true", "false"),
)
SECURE_VIEW_SPEC = ParameterSpec[bool](
    name="SECURE_VIEW",
    value_type=ParamType.BOOL,
    handlers=frozenset({Handler.SQL}),
    description="Create a secure view where supported by the warehouse.",
    default=False,
    allowed=("true", "false"),
)
SKIP_REJECTS_OVER_LIMIT_SPEC = ParameterSpec[bool](
    name="SKIP_REJECTS_OVER_LIMIT",
    value_type=ParamType.BOOL,
    handlers=frozenset({Handler.SQL}),
    description="Skip writing reject rows when rejects exceed REJECT_LIMIT.",
    default=False,
    allowed=("true", "false"),
)
SQL_BOOL_SPECS: dict[str, ParameterSpec[bool]] = {
    "ALLOW_EMPTY": ALLOW_EMPTY_SPEC,
    "SCHEMA_EVOLUTION": SCHEMA_EVOLUTION_SPEC,
    "PRESERVE_TARGET": PRESERVE_TARGET_SPEC,
    "HARD_DELETE": HARD_DELETE_SPEC,
    "SECURE_VIEW": SECURE_VIEW_SPEC,
    "SKIP_REJECTS_OVER_LIMIT": SKIP_REJECTS_OVER_LIMIT_SPEC,
}
SQL_LIST_SPECS: dict[str, ParameterSpec[tuple[str, ...]]] = {
    "MERGE_KEY": MERGE_KEY_SPEC,
    "MERGE_COMPARE_COLUMNS": MERGE_COMPARE_COLUMNS_SPEC,
}
EXTERNAL_LOCATION_SPEC = ParameterSpec[str](
    name="EXTERNAL_LOCATION",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.SQL}),
    description="Warehouse external storage URI for table creation.",
)
EXTERNAL_VOLUME_SPEC = ParameterSpec[str](
    name="EXTERNAL_VOLUME",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.SQL}),
    description="Snowflake Iceberg external volume name.",
)
BASE_LOCATION_SPEC = ParameterSpec[str](
    name="BASE_LOCATION",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.SQL}),
    description="Relative path under EXTERNAL_VOLUME for Iceberg table files.",
)
CATALOG_SPEC = ParameterSpec[str](
    name="CATALOG",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.SQL}),
    description="Catalog name override for Iceberg table storage.",
)

# PYTHON handler parameters
SCRIPT_KIND_SPEC = ParameterSpec[ScriptKind](
    name="SCRIPT_KIND",
    value_type=ParamType.ENUM,
    handlers=frozenset({Handler.PYTHON}),
    description="Whether a Python script performs ingestion or utility work.",
    allowed=tuple(ScriptKind),
)
LINEAGE_SOURCE_SPEC = ParameterSpec[tuple[str, ...]](
    name="LINEAGE_SOURCE",
    value_type=ParamType.LIST,
    handlers=frozenset({Handler.PYTHON}),
    description="Pipe-separated upstream source objects declared for a Python task.",
)
LINEAGE_COLUMNS_SPEC = ParameterSpec[tuple[str, ...]](
    name="LINEAGE_COLUMNS",
    value_type=ParamType.LIST,
    handlers=frozenset({Handler.PYTHON}),
    description="Pipe-separated column mappings declared for a Python task.",
)

# FILE_VALIDATION handler parameters
FILE_FORMAT_SPEC = ParameterSpec[UploadFormat](
    name="FILE_FORMAT",
    value_type=ParamType.ENUM,
    handlers=frozenset({Handler.FILE_VALIDATION}),
    description="Expected input file format for validation.",
    allowed=tuple(UploadFormat),
)
SHEET_NAME_SPEC = ParameterSpec[str](
    name="SHEET_NAME",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.FILE_VALIDATION}),
    description="Worksheet name when FILE_FORMAT=XLSX.",
)
ENCODING_SPEC = ParameterSpec[str](
    name="ENCODING",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.FILE_VALIDATION}),
    description="Text encoding when FILE_FORMAT is CSV or TXT.",
    default="utf-8",
)
MAX_FILE_MB_SPEC = ParameterSpec[float](
    name="MAX_FILE_MB",
    value_type=ParamType.FLOAT,
    handlers=frozenset({Handler.FILE_VALIDATION}),
    description="Per-task maximum file size in MiB.",
    config_default="Uploads.Max_file_mb",
    min_value=0,
)
REQUIRE_UPLOADS_SPEC = ParameterSpec[bool](
    name="REQUIRE_UPLOADS",
    value_type=ParamType.YES_NO,
    handlers=frozenset({Handler.FILE_VALIDATION}),
    description="Fail when no uploads are queued for validation.",
    default=False,
    allowed=("Y", "N"),
)
SOURCE_EVENT_SPEC = ParameterSpec[str](
    name="SOURCE_EVENT",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.FILE_VALIDATION}),
    description="Upstream EVENT_WAIT task code supplying files to validate.",
)

# EVENT_WAIT handler parameters
EVENT_FILE_SPEC = ParameterSpec[str](
    name="EVENT_FILE",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.EVENT_WAIT}),
    description="Filesystem glob pattern waited on by EVENT_WAIT.",
)
EVENT_SQL_SPEC = ParameterSpec[str](
    name="EVENT_SQL",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.EVENT_WAIT}),
    description="Read-only SELECT query waited on by EVENT_WAIT.",
)
EVENT_KEY_COLUMN_SPEC = ParameterSpec[str](
    name="EVENT_KEY_COLUMN",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.EVENT_WAIT}),
    description="Result column holding event keys for deduplicated EVENT_SQL consumption.",
)
EVENT_MAX_ROWS_SPEC = ParameterSpec[int](
    name="EVENT_MAX_ROWS",
    value_type=ParamType.INT,
    handlers=frozenset({Handler.EVENT_WAIT}),
    description="Maximum rows admitted per EVENT_SQL evaluation.",
    default=10000,
    min_value=1,
)
EVENT_SETTLE_SECONDS_SPEC = ParameterSpec[float](
    name="EVENT_SETTLE_SECONDS",
    value_type=ParamType.FLOAT,
    handlers=frozenset({Handler.EVENT_WAIT}),
    description="Quiet window in seconds before a matching file is admitted.",
    default=30.0,
    min_value=0.0,
)
EVENT_TIMEOUT_MINUTES_SPEC = ParameterSpec[float](
    name="EVENT_TIMEOUT_MINUTES",
    value_type=ParamType.FLOAT,
    handlers=frozenset({Handler.EVENT_WAIT}),
    description="Wait timeout in minutes, or NONE for indefinite wait.",
    default=60.0,
    min_value=0.0,
)
EVENT_ON_TIMEOUT_SPEC = ParameterSpec[str](
    name="EVENT_ON_TIMEOUT",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.EVENT_WAIT}),
    description="Outcome when EVENT_WAIT times out: FAIL or SKIP.",
    default="FAIL",
    allowed=("FAIL", "SKIP"),
)
EVENT_POLL_SECONDS_SPEC = ParameterSpec[float](
    name="EVENT_POLL_SECONDS",
    value_type=ParamType.FLOAT,
    handlers=frozenset({Handler.EVENT_WAIT}),
    description="Polling interval in seconds between EVENT_WAIT checks.",
    default=60.0,
    min_value=1.0,
)

# RUN_PIPELINE handler parameters
TRIGGER_PIPELINE_CODE_SPEC = ParameterSpec[str](
    name="TRIGGER_PIPELINE_CODE",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.RUN_PIPELINE}),
    description="Child pipeline code triggered by RUN_PIPELINE.",
)
TRIGGER_MODE_SPEC = ParameterSpec[TriggerMode](
    name="TRIGGER_MODE",
    value_type=ParamType.ENUM,
    handlers=frozenset({Handler.RUN_PIPELINE}),
    description="Whether RUN_PIPELINE waits for the child run (WAIT) or detaches (DETACH).",
    default=TriggerMode.WAIT,
    allowed=tuple(TriggerMode),
)
TRIGGER_TIMEOUT_MINUTES_SPEC = ParameterSpec[float](
    name="TRIGGER_TIMEOUT_MINUTES",
    value_type=ParamType.FLOAT,
    handlers=frozenset({Handler.RUN_PIPELINE}),
    description="Maximum minutes to wait for a triggered child run, or NONE.",
    min_value=0.0,
)

# ALERT handler parameters
ALERT_CHANNEL_SPEC = ParameterSpec[str](
    name="ALERT_CHANNEL",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.ALERT}),
    description="Project alert channel name for delivery.",
)
ALERT_ON_SPEC = ParameterSpec[AlertTrigger](
    name="ALERT_ON",
    value_type=ParamType.ENUM,
    handlers=frozenset({Handler.ALERT}),
    description="Pipeline event that triggers the alert.",
    allowed=tuple(AlertTrigger),
)
ALERT_SUBJECT_SPEC = ParameterSpec[str](
    name="ALERT_SUBJECT",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.ALERT}),
    description="Custom alert subject template.",
)
ALERT_BODY_SPEC = ParameterSpec[str](
    name="ALERT_BODY",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.ALERT}),
    description="Custom alert body template.",
)
EMAIL_TEMPLATE_SPEC = ParameterSpec[str](
    name="EMAIL_TEMPLATE",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.ALERT}),
    description="Email template file path for formatted alert delivery.",
)
EMAIL_TEMPLATE_TEXT_SPEC = ParameterSpec[str](
    name="EMAIL_TEMPLATE_TEXT",
    value_type=ParamType.STRING,
    handlers=frozenset({Handler.ALERT}),
    description="Inline email template text for formatted alert delivery.",
)
EMAIL_PIPELINES_SPEC = ParameterSpec[tuple[str, ...]](
    name="EMAIL_PIPELINES",
    value_type=ParamType.LIST,
    handlers=frozenset({Handler.ALERT}),
    description="Pipe-separated pipeline codes summarized in an email alert.",
)

COMMON_SPECS: tuple[ParameterSpec[object], ...] = (
    POOL_SPEC,
    CPU_REQUEST_SPEC,
    MEMORY_REQUEST_MB_SPEC,
    TASK_TIMEOUT_SECONDS_SPEC,
    DOCUMENTATION_SPEC,
    FAIL_PIPELINE_IF_FAILED_SPEC,
    FAIL_PIPELINE_IF_NOT_RUN_SPEC,
    RETRIES_SPEC,
    RETRY_DELAY_SECONDS_SPEC,
    RETRY_BACKOFF_SPEC,
    RETRY_ON_SPEC,
)

ALL_SPECS: tuple[ParameterSpec[object], ...] = (
    *COMMON_SPECS,
    SCRIPT_FILE_SPEC,
    INPUT_PARAMS_SPEC,
    SQL_ACTION_SPEC,
    TARGET_OBJECT_SPEC,
    SELECT_QUERY_SPEC,
    PIPELINE_RUN_ID_SUBSTITUTION_SPEC,
    PIPELINE_ID_SUBSTITUTION_SPEC,
    TASK_RUN_ID_SUBSTITUTION_SPEC,
    PIPELINE_RUN_ID_FILTER_SPEC,
    RUN_DATE_SUBSTITUTION_SPEC,
    MERGE_KEY_SPEC,
    MERGE_COMPARE_COLUMNS_SPEC,
    MERGE_DEDUPE_ORDER_SPEC,
    SETUP_FOR_SPEC,
    TABLE_FORMAT_SPEC,
    REJECT_LIMIT_SPEC,
    WATERMARK_COLUMN_SPEC,
    WATERMARK_TYPE_SPEC,
    WATERMARK_START_SPEC,
    WATERMARK_SOURCE_PIPELINES_SPEC,
    SCHEMA_EVOLUTION_SPEC,
    ALLOW_EMPTY_SPEC,
    PRESERVE_TARGET_SPEC,
    HARD_DELETE_SPEC,
    SECURE_VIEW_SPEC,
    SKIP_REJECTS_OVER_LIMIT_SPEC,
    EXTERNAL_LOCATION_SPEC,
    EXTERNAL_VOLUME_SPEC,
    BASE_LOCATION_SPEC,
    CATALOG_SPEC,
    SCRIPT_KIND_SPEC,
    LINEAGE_SOURCE_SPEC,
    LINEAGE_COLUMNS_SPEC,
    FILE_FORMAT_SPEC,
    SHEET_NAME_SPEC,
    ENCODING_SPEC,
    MAX_FILE_MB_SPEC,
    REQUIRE_UPLOADS_SPEC,
    SOURCE_EVENT_SPEC,
    EVENT_FILE_SPEC,
    EVENT_SQL_SPEC,
    EVENT_KEY_COLUMN_SPEC,
    EVENT_MAX_ROWS_SPEC,
    EVENT_SETTLE_SECONDS_SPEC,
    EVENT_TIMEOUT_MINUTES_SPEC,
    EVENT_ON_TIMEOUT_SPEC,
    EVENT_POLL_SECONDS_SPEC,
    TRIGGER_PIPELINE_CODE_SPEC,
    TRIGGER_MODE_SPEC,
    TRIGGER_TIMEOUT_MINUTES_SPEC,
    ALERT_CHANNEL_SPEC,
    ALERT_ON_SPEC,
    ALERT_SUBJECT_SPEC,
    ALERT_BODY_SPEC,
    EMAIL_TEMPLATE_SPEC,
    EMAIL_TEMPLATE_TEXT_SPEC,
    EMAIL_PIPELINES_SPEC,
)

SPEC_BY_NAME: dict[str, ParameterSpec[object]] = {spec.name: spec for spec in ALL_SPECS}
COMMON_PARAMETER_NAMES: frozenset[str] = frozenset(spec.name for spec in COMMON_SPECS)


def handler_specs(handler: Handler) -> tuple[ParameterSpec[object], ...]:
    """Return every parameter specification accepted by ``handler``."""
    return tuple(spec for spec in ALL_SPECS if handler in spec.handlers)


def handler_parameter_names(handler: Handler) -> frozenset[str]:
    """Return handler-specific parameter names (excluding common parameters)."""
    return frozenset(
        spec.name
        for spec in ALL_SPECS
        if handler in spec.handlers and spec.name not in COMMON_PARAMETER_NAMES
    )


def all_parameter_names() -> frozenset[str]:
    """Return every built-in parameter name declared across all handlers."""
    return frozenset(SPEC_BY_NAME)


def _format_scalar(value: object, value_type: ParamType) -> str:
    if isinstance(value, bool):
        if value_type == ParamType.YES_NO:
            return "Y" if value else "N"
        return "true" if value else "false"
    return str(value)


def format_default(
    spec: ParameterSpec[object],
    handler: Handler | None = None,
    *,
    markdown: bool = False,
) -> str:
    """Format a parameter's declared default, including config-driven and per-handler overrides."""
    if handler is not None and handler in spec.handler_defaults:
        text = _format_scalar(spec.handler_defaults[handler], spec.value_type)
        return f"`{text}`" if markdown else text
    if spec.config_default is not None:
        base = f"from `{spec.config_default}`" if markdown else f"from {spec.config_default}"
        notes: list[str] = []
        if handler is None:
            for override_handler, override_val in spec.handler_defaults.items():
                val = _format_scalar(override_val, spec.value_type)
                notes.append(
                    f"`{val}` for `{override_handler}`"
                    if markdown
                    else f"{val} for {override_handler}"
                )
            for (override_handler, kind), override_val in spec.script_kind_defaults.items():
                val = _format_scalar(override_val, spec.value_type)
                notes.append(
                    f"`{val}` for `{override_handler}` `{kind}`"
                    if markdown
                    else f"{val} for {override_handler} {kind}"
                )
        else:
            for (override_handler, kind), override_val in spec.script_kind_defaults.items():
                if override_handler == handler:
                    val = _format_scalar(override_val, spec.value_type)
                    notes.append(f"`{val}` for `{kind}`" if markdown else f"{val} for {kind}")
        return f"{base} ({'; '.join(notes)})" if notes else base
    if spec.default is not None:
        text = _format_scalar(spec.default, spec.value_type)
        return f"`{text}`" if markdown else text
    return ""


def format_allowed(
    spec: ParameterSpec[object],
    handler: Handler | None = None,
    *,
    markdown: bool = False,
) -> str:
    """Format a parameter's allowed values or numeric bounds from the registry."""
    allowed = spec.allowed_for(handler)
    if allowed:
        return ", ".join(f"`{item}`" for item in allowed) if markdown else ", ".join(allowed)
    if spec.min_value is not None and spec.max_value is not None:
        text = f"{spec.min_value:g}..{spec.max_value:g}"
        return f"`{text}`" if markdown else text
    if spec.min_value is not None:
        text = f">= {spec.min_value:g}"
        return f"`{text}`" if markdown else text
    if spec.max_value is not None:
        text = f"<= {spec.max_value:g}"
        return f"`{text}`" if markdown else text
    return ""


def parameter_metadata(
    name: str,
    handler: Handler | None = None,
    *,
    markdown: bool = False,
) -> tuple[str, str, str, str]:
    """Return ``(type, default, allowed, description)`` for ``name`` from the registry."""
    spec = SPEC_BY_NAME.get(name)
    if spec is None:
        return ("", "", "", "")
    type_label = f"`{spec.value_type}`" if markdown else str(spec.value_type)
    return (
        type_label,
        format_default(spec, handler, markdown=markdown),
        format_allowed(spec, handler, markdown=markdown),
        spec.description,
    )
