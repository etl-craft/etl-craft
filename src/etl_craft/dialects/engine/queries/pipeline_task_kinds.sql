-- Each active task's handler with its SQL action or script kind, for the grid's task icons.
SELECT
    t.TASK_CODE AS task_code,
    t.TASK_TYPE AS handler,
    MAX(p.PARAMETER_VALUE) AS detail
FROM CFG_TASKS t
LEFT JOIN CFG_TASK_PARAMETERS p
    ON p.TASK_ID = t.TASK_ID
    AND p.ACTIVE_FLAG = 'Y'
    AND p.PARAMETER_NAME IN ('SQL_ACTION', 'SCRIPT_KIND')
WHERE t.PIPELINE_ID = :pipeline_id AND t.ACTIVE_FLAG = 'Y'
GROUP BY t.TASK_CODE, t.TASK_TYPE
