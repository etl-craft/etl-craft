WITH own_tasks AS (SELECT TASK_ID AS task_id FROM CFG_TASKS WHERE PIPELINE_ID=:pipeline_id),
wanted_tasks AS (SELECT TASK_ID AS task_id
FROM own_tasks
UNION
SELECT DEPENDS_ON_TASK_ID AS task_id
FROM CFG_TASK_DEPENDENCIES
WHERE TASK_ID IN (SELECT TASK_ID FROM own_tasks)),
wanted_pipelines AS (SELECT :pipeline_id AS pipeline_id
UNION
SELECT PIPELINE_ID AS pipeline_id
FROM CFG_TASKS
WHERE TASK_ID IN (SELECT TASK_ID FROM wanted_tasks)
UNION
SELECT DEPENDS_ON_PIPELINE_ID AS pipeline_id
FROM CFG_PIPELINE_DEPENDENCIES
WHERE PIPELINE_ID=:pipeline_id),
wanted_tables AS (SELECT TARGET_TABLE_ID AS table_id
FROM CFG_TASKS
WHERE TASK_ID IN (SELECT TASK_ID FROM wanted_tasks)
UNION
SELECT TARGET_TABLE_ID AS table_id
FROM CFG_BUSINESS_RULES
WHERE TASK_ID IN (SELECT TASK_ID FROM own_tasks))
SELECT CAST(json_object('_version',
    2,
    'CFG_PIPELINES',
    json_object('columns',
        json(
            '["pipeline_id", "pipeline_code", "pipeline_name", "description", "run_schedule", "sla_hours", "refresh_type", "active_flag", "pipeline_parameters", "created_by", "created_at", "updated_by", "updated_at", "schedule_timezone", "catchup_flag", "max_catchup_runs", "overlap_policy", "schedule_start_date", "max_parallel_tasks", "priority", "project_id", "block_on_reparse_error_flag", "start_condition", "consume_repairs_flag", "calendar_id", "non_business_day_policy", "stewardable_flag", "auto_restart_condition"]'
            ),
        'rows',
        json(COALESCE((SELECT json_group_array(json_object('project_id',
            r.project_id,
            'pipeline_id',
            r.pipeline_id,
            'pipeline_code',
            r.pipeline_code,
            'start_condition',
            r.start_condition,
            'consume_repairs_flag',
            r.consume_repairs_flag,
            'pipeline_name',
            r.pipeline_name,
            'description',
            r.description,
            'run_schedule',
            r.run_schedule,
            'sla_hours',
            r.sla_hours,
            'refresh_type',
            r.refresh_type,
            'active_flag',
            r.active_flag,
            'pipeline_parameters',
            r.pipeline_parameters,
            'created_by',
            r.created_by,
            'created_at',
            r.created_at,
            'updated_by',
            r.updated_by,
            'updated_at',
            r.updated_at,
            'schedule_timezone',
            r.schedule_timezone,
            'catchup_flag',
            r.catchup_flag,
            'max_catchup_runs',
            r.max_catchup_runs,
            'overlap_policy',
            r.overlap_policy,
            'schedule_start_date',
            r.schedule_start_date,
            'max_parallel_tasks',
            r.max_parallel_tasks,
            'priority',
            r.priority,
            'block_on_reparse_error_flag',
            r.block_on_reparse_error_flag,
            'calendar_id',
            r.calendar_id,
            'non_business_day_policy',
            r.non_business_day_policy,
            'stewardable_flag',
            r.stewardable_flag,
            'auto_restart_condition',
            r.auto_restart_condition))
FROM (SELECT *
FROM CFG_PIPELINES
WHERE PIPELINE_ID IN (SELECT PIPELINE_ID FROM wanted_pipelines)
ORDER BY pipeline_id) r), '[]'))),
'CFG_TASKS',
    json_object('columns',
        json(
            '["task_id", "task_code", "pipeline_id", "task_type", "run_condition", "active_flag", "created_by", "created_at", "updated_by", "updated_at", "target_table_id", "target_active_flag"]'
            ),
        'rows',
        json(COALESCE((SELECT json_group_array(json_object('task_id',
            r.task_id,
            'task_code',
            r.task_code,
            'pipeline_id',
            r.pipeline_id,
            'task_type',
            r.task_type,
            'run_condition',
            r.run_condition,
            'active_flag',
            r.active_flag,
            'created_by',
            r.created_by,
            'created_at',
            r.created_at,
            'updated_by',
            r.updated_by,
            'updated_at',
            r.updated_at,
            'target_table_id',
            r.target_table_id,
            'target_active_flag',
            r.target_active_flag))
FROM (SELECT *
FROM CFG_TASKS
WHERE TASK_ID IN (SELECT TASK_ID FROM wanted_tasks)
ORDER BY task_id) r), '[]'))),
'CFG_TASK_PARAMETERS',
    json_object('columns',
        json(
            '["task_parameter_id", "task_id", "parameter_name", "parameter_value", "active_flag", "created_by", "created_at", "updated_by", "updated_at"]'
            ),
        'rows',
        json(COALESCE((SELECT json_group_array(json_object('task_parameter_id',
            r.task_parameter_id,
            'task_id',
            r.task_id,
            'parameter_name',
            r.parameter_name,
            'parameter_value',
            r.parameter_value,
            'active_flag',
            r.active_flag,
            'created_by',
            r.created_by,
            'created_at',
            r.created_at,
            'updated_by',
            r.updated_by,
            'updated_at',
            r.updated_at))
FROM (SELECT *
FROM CFG_TASK_PARAMETERS
WHERE TASK_ID IN (SELECT TASK_ID FROM own_tasks)
ORDER BY task_parameter_id) r), '[]'))),
'CFG_TASK_DEPENDENCIES',
    json_object('columns',
        json(
            '["task_dependency_id", "pipeline_id", "task_id", "depends_on_pipeline_id", "depends_on_task_id", "active_flag", "created_by", "created_at", "updated_by", "updated_at"]'
            ),
        'rows',
        json(COALESCE((SELECT json_group_array(json_object('task_dependency_id',
            r.task_dependency_id,
            'pipeline_id',
            r.pipeline_id,
            'task_id',
            r.task_id,
            'depends_on_pipeline_id',
            r.depends_on_pipeline_id,
            'depends_on_task_id',
            r.depends_on_task_id,
            'active_flag',
            r.active_flag,
            'created_by',
            r.created_by,
            'created_at',
            r.created_at,
            'updated_by',
            r.updated_by,
            'updated_at',
            r.updated_at))
FROM (SELECT *
FROM CFG_TASK_DEPENDENCIES
WHERE TASK_ID IN (SELECT TASK_ID FROM own_tasks)
ORDER BY task_dependency_id) r), '[]'))),
'CFG_PIPELINE_DEPENDENCIES',
    json_object('columns',
        json(
            '["pipeline_dependency_id", "pipeline_id", "depends_on_pipeline_id", "active_flag", "created_by", "created_at", "updated_by", "updated_at"]'
            ),
        'rows',
        json(COALESCE((SELECT json_group_array(json_object('pipeline_dependency_id',
            r.pipeline_dependency_id,
            'pipeline_id',
            r.pipeline_id,
            'depends_on_pipeline_id',
            r.depends_on_pipeline_id,
            'active_flag',
            r.active_flag,
            'created_by',
            r.created_by,
            'created_at',
            r.created_at,
            'updated_by',
            r.updated_by,
            'updated_at',
            r.updated_at))
FROM (SELECT *
FROM CFG_PIPELINE_DEPENDENCIES
WHERE PIPELINE_ID=:pipeline_id
ORDER BY pipeline_dependency_id) r), '[]'))),
'CFG_BUSINESS_RULES',
    json_object('columns',
        json(
            '["business_rule_id", "rule_name", "pipeline_id", "task_id", "rule_sql", "rule_type", "rule_key_column", "rule_level", "wave_number", "active_flag", "created_by", "created_at", "updated_by", "updated_at", "target_table_id"]'
            ),
        'rows',
        json(COALESCE((SELECT json_group_array(json_object('business_rule_id',
            r.business_rule_id,
            'rule_name',
            r.rule_name,
            'pipeline_id',
            r.pipeline_id,
            'task_id',
            r.task_id,
            'rule_sql',
            r.rule_sql,
            'rule_type',
            r.rule_type,
            'rule_key_column',
            r.rule_key_column,
            'rule_level',
            r.rule_level,
            'wave_number',
            r.wave_number,
            'active_flag',
            r.active_flag,
            'created_by',
            r.created_by,
            'created_at',
            r.created_at,
            'updated_by',
            r.updated_by,
            'updated_at',
            r.updated_at,
            'target_table_id',
            r.target_table_id))
FROM (SELECT *
FROM CFG_BUSINESS_RULES
WHERE TASK_ID IN (SELECT TASK_ID FROM own_tasks)
ORDER BY business_rule_id) r), '[]'))),
'CFG_LOAD_RULES',
    json_object('columns',
        json(
            '["load_rule_id", "pipeline_id", "task_id", "column_name", "problem", "action", "row_limit", "date_format", "timezone", "active_flag", "created_by", "created_at", "updated_by", "updated_at"]'
            ),
        'rows',
        json(COALESCE((SELECT json_group_array(json_object('load_rule_id',
            r.load_rule_id,
            'pipeline_id',
            r.pipeline_id,
            'task_id',
            r.task_id,
            'column_name',
            r.column_name,
            'problem',
            r.problem,
            'action',
            r.action,
            'row_limit',
            r.row_limit,
            'date_format',
            r.date_format,
            'timezone',
            r.timezone,
            'active_flag',
            r.active_flag,
            'created_by',
            r.created_by,
            'created_at',
            r.created_at,
            'updated_by',
            r.updated_by,
            'updated_at',
            r.updated_at))
FROM (SELECT *
FROM CFG_LOAD_RULES
WHERE TASK_ID IN (SELECT TASK_ID FROM own_tasks)
ORDER BY load_rule_id) r), '[]'))),
'CFG_TABLES',
    json_object('columns',
        json(
            '["table_id", "catalog_name", "schema_name", "table_name", "object_type", "active_flag", "created_by", "created_at", "updated_by", "updated_at", "project_id", "reject_retention_days", "snapshot_retention_days", "orphan_retention_days", "documentation"]'
            ),
        'rows',
        json(COALESCE((SELECT json_group_array(json_object('project_id',
            r.project_id,
            'table_id',
            r.table_id,
            'catalog_name',
            r.catalog_name,
            'schema_name',
            r.schema_name,
            'table_name',
            r.table_name,
            'object_type',
            r.object_type,
            'active_flag',
            r.active_flag,
            'created_by',
            r.created_by,
            'created_at',
            r.created_at,
            'updated_by',
            r.updated_by,
            'updated_at',
            r.updated_at,
            'reject_retention_days',
            r.reject_retention_days,
            'snapshot_retention_days',
            r.snapshot_retention_days,
            'orphan_retention_days',
            r.orphan_retention_days,
            'documentation',
            r.documentation))
FROM (SELECT *
FROM CFG_TABLES
WHERE TABLE_ID IN (SELECT TABLE_ID FROM wanted_tables)
ORDER BY table_id) r), '[]'))),
'CFG_COLUMNS',
    json_object('columns',
        json(
            '["column_id", "table_id", "column_name", "data_type", "column_position", "nullable_flag", "documentation", "active_flag", "created_by", "created_at", "updated_by", "updated_at"]'
            ),
        'rows',
        json(COALESCE((SELECT json_group_array(json_object('column_id',
            r.column_id,
            'table_id',
            r.table_id,
            'column_name',
            r.column_name,
            'data_type',
            r.data_type,
            'column_position',
            r.column_position,
            'nullable_flag',
            r.nullable_flag,
            'documentation',
            r.documentation,
            'active_flag',
            r.active_flag,
            'created_by',
            r.created_by,
            'created_at',
            r.created_at,
            'updated_by',
            r.updated_by,
            'updated_at',
            r.updated_at))
FROM (SELECT *
FROM CFG_COLUMNS
WHERE TABLE_ID IN (SELECT TABLE_ID FROM wanted_tables)
ORDER BY column_id) r), '[]')))) AS text) AS snapshot
