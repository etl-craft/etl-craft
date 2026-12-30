INSERT INTO AUD_LOAD_RULE_COUNTS (
    PROJECT_ID,
    PIPELINE_RUN_ID,
    TASK_RUN_ID,
    ATTEMPT_ID,
    COLUMN_NAME,
    PROBLEM,
    ACTION,
    ROW_COUNT,
    CREATED_BY,
    CREATED_BY_KIND,
    CREATED_AT
) VALUES (
    :project_id,
    :pipeline_run_id,
    :task_run_id,
    :attempt_id,
    :column_name,
    :problem,
    :action,
    :row_count,
    :created_by,
    :created_by_kind,
    :created_at
)
