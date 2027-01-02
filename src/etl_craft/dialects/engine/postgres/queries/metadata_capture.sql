WITH own_tasks AS (SELECT TASK_ID AS task_id
FROM CFG_TASKS
WHERE PIPELINE_ID=CAST(:pipeline_id AS bigint)),
wanted_tasks AS (SELECT TASK_ID AS task_id
FROM own_tasks
UNION
SELECT DEPENDS_ON_TASK_ID AS task_id
FROM CFG_TASK_DEPENDENCIES
WHERE TASK_ID IN (SELECT TASK_ID FROM own_tasks)),
wanted_pipelines AS (SELECT CAST(:pipeline_id AS bigint) AS pipeline_id
UNION
SELECT PIPELINE_ID AS pipeline_id
FROM CFG_TASKS
WHERE TASK_ID IN (SELECT TASK_ID FROM wanted_tasks)
UNION
SELECT DEPENDS_ON_PIPELINE_ID AS pipeline_id
FROM CFG_PIPELINE_DEPENDENCIES
WHERE PIPELINE_ID=CAST(:pipeline_id AS bigint)),
wanted_tables AS (SELECT TARGET_TABLE_ID AS table_id
FROM CFG_TASKS
WHERE TASK_ID IN (SELECT TASK_ID FROM wanted_tasks)
UNION
SELECT TARGET_TABLE_ID AS table_id
FROM CFG_BUSINESS_RULES
WHERE TASK_ID IN (SELECT TASK_ID FROM own_tasks))
SELECT CAST(jsonb_build_object('_version',
    2,
    'CFG_PIPELINES',
    jsonb_build_object('columns',
        CAST(
            '["pipeline_id", "pipeline_code", "pipeline_name", "description", "run_schedule", "sla_hours", "refresh_type", "active_flag", "pipeline_parameters", "created_by", "created_at", "updated_by", "updated_at", "schedule_timezone", "catchup_flag", "max_catchup_runs", "overlap_policy", "schedule_start_date", "max_parallel_tasks", "priority", "project_id", "block_on_reparse_error_flag", "start_condition", "consume_repairs_flag", "calendar_id", "non_business_day_policy", "stewardable_flag", "auto_restart_condition"]'
             AS jsonb),
        'rows',
        COALESCE((SELECT jsonb_agg(to_jsonb(r) - 'commit_positions')
FROM (SELECT p.*
FROM wanted_pipelines w
CROSS JOIN LATERAL (SELECT * FROM CFG_PIPELINES p WHERE p.PIPELINE_ID=w.PIPELINE_ID LIMIT 1) p
ORDER BY p.pipeline_id) r), '[]'::jsonb)),
'CFG_TASKS',
    jsonb_build_object('columns',
        CAST(
            '["task_id", "task_code", "pipeline_id", "task_type", "run_condition", "active_flag", "created_by", "created_at", "updated_by", "updated_at", "target_table_id", "target_active_flag"]'
             AS jsonb),
        'rows',
        COALESCE((SELECT jsonb_agg(to_jsonb(r))
FROM (SELECT *
FROM CFG_TASKS
WHERE TASK_ID IN (SELECT TASK_ID FROM wanted_tasks)
ORDER BY task_id) r), '[]'::jsonb)),
'CFG_TASK_PARAMETERS',
    jsonb_build_object('columns',
        CAST(
            '["task_parameter_id", "task_id", "parameter_name", "parameter_value", "active_flag", "created_by", "created_at", "updated_by", "updated_at"]'
             AS jsonb),
        'rows',
        COALESCE((SELECT jsonb_agg(to_jsonb(r))
FROM (SELECT *
FROM CFG_TASK_PARAMETERS
WHERE TASK_ID IN (SELECT TASK_ID FROM own_tasks)
ORDER BY task_parameter_id) r), '[]'::jsonb)),
'CFG_TASK_DEPENDENCIES',
    jsonb_build_object('columns',
        CAST(
            '["task_dependency_id", "pipeline_id", "task_id", "depends_on_pipeline_id", "depends_on_task_id", "active_flag", "created_by", "created_at", "updated_by", "updated_at"]'
             AS jsonb),
        'rows',
        COALESCE((SELECT jsonb_agg(to_jsonb(r))
FROM (SELECT *
FROM CFG_TASK_DEPENDENCIES
WHERE TASK_ID IN (SELECT TASK_ID FROM own_tasks)
ORDER BY task_dependency_id) r), '[]'::jsonb)),
'CFG_PIPELINE_DEPENDENCIES',
    jsonb_build_object('columns',
        CAST(
            '["pipeline_dependency_id", "pipeline_id", "depends_on_pipeline_id", "active_flag", "created_by", "created_at", "updated_by", "updated_at"]'
             AS jsonb),
        'rows',
        COALESCE((SELECT jsonb_agg(to_jsonb(r))
FROM (SELECT *
FROM CFG_PIPELINE_DEPENDENCIES
WHERE PIPELINE_ID=CAST(:pipeline_id AS bigint)
ORDER BY pipeline_dependency_id) r), '[]'::jsonb)),
'CFG_BUSINESS_RULES',
    jsonb_build_object('columns',
        CAST(
            '["business_rule_id", "rule_name", "pipeline_id", "task_id", "rule_sql", "rule_type", "rule_key_column", "rule_level", "wave_number", "active_flag", "created_by", "created_at", "updated_by", "updated_at", "target_table_id"]'
             AS jsonb),
        'rows',
        COALESCE((SELECT jsonb_agg(to_jsonb(r))
FROM (SELECT *
FROM CFG_BUSINESS_RULES
WHERE TASK_ID IN (SELECT TASK_ID FROM own_tasks)
ORDER BY business_rule_id) r), '[]'::jsonb)),
'CFG_LOAD_RULES',
    jsonb_build_object('columns',
        CAST(
            '["load_rule_id", "pipeline_id", "task_id", "column_name", "problem", "action", "row_limit", "date_format", "timezone", "active_flag", "created_by", "created_at", "updated_by", "updated_at"]'
             AS jsonb),
        'rows',
        COALESCE((SELECT jsonb_agg(to_jsonb(r))
FROM (SELECT *
FROM CFG_LOAD_RULES
WHERE TASK_ID IN (SELECT TASK_ID FROM own_tasks)
ORDER BY load_rule_id) r), '[]'::jsonb)),
'CFG_TABLES',
    jsonb_build_object('columns',
        CAST(
            '["table_id", "catalog_name", "schema_name", "table_name", "object_type", "active_flag", "created_by", "created_at", "updated_by", "updated_at", "project_id", "reject_retention_days", "snapshot_retention_days", "orphan_retention_days", "documentation"]'
             AS jsonb),
        'rows',
        COALESCE((SELECT jsonb_agg(to_jsonb(r))
FROM (SELECT *
FROM CFG_TABLES
WHERE TABLE_ID IN (SELECT TABLE_ID FROM wanted_tables)
ORDER BY table_id) r), '[]'::jsonb)),
'CFG_COLUMNS',
    jsonb_build_object('columns',
        CAST(
            '["column_id", "table_id", "column_name", "data_type", "column_position", "nullable_flag", "documentation", "active_flag", "created_by", "created_at", "updated_by", "updated_at"]'
             AS jsonb),
        'rows',
        COALESCE((SELECT jsonb_agg(to_jsonb(r))
FROM (SELECT *
FROM CFG_COLUMNS
WHERE TABLE_ID IN (SELECT TABLE_ID FROM wanted_tables)
ORDER BY column_id) r), '[]'::jsonb))) AS text) AS snapshot
