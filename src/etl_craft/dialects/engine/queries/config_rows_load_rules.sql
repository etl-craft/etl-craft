SELECT r.LOAD_RULE_ID AS row_id,
    r.ACTIVE_FLAG AS active_flag,
    CASE
    WHEN r.PIPELINE_ID = t.PIPELINE_ID THEN 'Y'
    ELSE 'N' END AS well_formed,
    r.TASK_ID AS task_id,
    p.PIPELINE_CODE AS pipeline_code,
    t.TASK_CODE AS task_code,
    r.COLUMN_NAME AS column_name,
    r.PROBLEM AS problem,
    r.ACTION AS action,
    r.ROW_LIMIT AS row_limit,
    r.DATE_FORMAT AS date_format,
    r.TIME_ZONE AS time_zone
FROM CFG_LOAD_RULES r
JOIN CFG_TASKS t
ON t.TASK_ID = r.TASK_ID
JOIN CFG_PIPELINES p
ON p.PIPELINE_ID = t.PIPELINE_ID
WHERE p.PROJECT_ID = :project_id
ORDER BY 1
