-- Each event wait of :run_ids: when it began, and when its task ended (NULL while it waits).
SELECT
    w.PIPELINE_RUN_ID AS pipeline_run_id,
    w.FIRST_CHECK_AT AS first_check_at,
    t.END_DATE AS ended_at
FROM AUD_GATE_WAITS w
LEFT JOIN AUD_TASK_RUN_LOG t ON t.PIPELINE_RUN_ID = w.PIPELINE_RUN_ID AND t.TASK_ID = w.TASK_ID
WHERE w.WAIT_KIND = 'EVENT' AND w.PIPELINE_RUN_ID IN :run_ids
