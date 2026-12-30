SELECT r.LOAD_RULE_ID AS load_rule_id,
    r.PIPELINE_ID AS pipeline_id,
    r.TASK_ID AS task_id,
    r.COLUMN_NAME AS column_name,
    r.PROBLEM AS problem,
    r.ACTION AS action,
    r.ROW_LIMIT AS row_limit,
    r.DATE_FORMAT AS date_format,
    r.TIME_ZONE AS time_zone,
    r.ACTIVE_FLAG AS active_flag
FROM CFG_LOAD_RULES r
WHERE r.TASK_ID = :task_id
  AND r.ACTIVE_FLAG = 'Y'
ORDER BY r.LOAD_RULE_ID
