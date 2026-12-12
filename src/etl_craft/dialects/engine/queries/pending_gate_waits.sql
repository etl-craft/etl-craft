-- Pending waits on the exact active runs visible to the caller.
SELECT w.PIPELINE_RUN_ID AS pipeline_run_id, w.TASK_ID AS task_id, t.TASK_CODE AS task_code,
       w.FIRST_CHECK_AT AS first_check_at, w.NEXT_CHECK_AT AS next_check_at,
       w.LOOKS AS looks, w.WAIT_UNTIL AS wait_until, w.WAIT_KIND AS wait_kind,
       w.EVENT_OBSERVATIONS AS observations
FROM AUD_GATE_WAITS w
LEFT JOIN CFG_TASKS t ON t.TASK_ID=w.TASK_ID
WHERE w.PIPELINE_RUN_ID IN :run_ids AND w.NEXT_CHECK_AT IS NOT NULL
ORDER BY w.PIPELINE_RUN_ID, w.TASK_ID, w.WAIT_KIND
