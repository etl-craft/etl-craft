-- Latest attempt's load-rule counts per task for one pipeline run (alert delivery).
SELECT t.TASK_CODE AS task_code,
       c.COLUMN_NAME AS column_name,
       c.PROBLEM AS problem,
       c.ACTION AS action,
       c.ROW_COUNT AS row_count
FROM AUD_LOAD_RULE_COUNTS c
JOIN AUD_TASK_RUN_LOG tr ON tr.TASK_RUN_ID = c.TASK_RUN_ID
JOIN CFG_TASKS t ON t.TASK_ID = tr.TASK_ID
WHERE c.PIPELINE_RUN_ID = :pipeline_run_id
  AND c.ATTEMPT_ID = (
      SELECT MAX(a.ATTEMPT_ID)
      FROM AUD_TASK_ATTEMPTS a
      WHERE a.TASK_RUN_ID = c.TASK_RUN_ID
  )
ORDER BY t.TASK_CODE, c.COLUMN_NAME, c.PROBLEM, c.ACTION
