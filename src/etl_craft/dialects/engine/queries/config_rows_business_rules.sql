SELECT r.BUSINESS_RULE_ID AS row_id,
    r.ACTIVE_FLAG AS active_flag,
    CASE
    WHEN r.PIPELINE_ID = t.PIPELINE_ID THEN 'Y'
    ELSE 'N' END AS well_formed,
    r.TASK_ID AS task_id,
    r.TARGET_TABLE_ID AS table_id,
    p.PIPELINE_CODE AS pipeline_code,
    t.TASK_CODE AS task_code,
    r.RULE_NAME AS rule_name,
    r.WAVE_NUMBER AS wave_number,
    r.RULE_TYPE AS rule_type,
    r.RULE_LEVEL AS rule_level,
    r.RULE_KEY_COLUMN AS rule_key_column,
    o.CATALOG_NAME AS target_catalog_name,
    o.SCHEMA_NAME AS target_schema_name,
    o.TABLE_NAME AS target_table_name,
    r.RULE_SQL AS rule_sql
FROM CFG_BUSINESS_RULES r
JOIN CFG_TASKS t
ON t.TASK_ID = r.TASK_ID
JOIN CFG_PIPELINES p
ON p.PIPELINE_ID = t.PIPELINE_ID
JOIN CFG_TABLES o
ON o.TABLE_ID=r.TARGET_TABLE_ID
WHERE p.PROJECT_ID=:project_id
ORDER BY 1
