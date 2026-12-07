-- What each of :run_ids spent its time on. EVENT rows: each event wait, from its first check
-- to its task's end (NULL while it waits). ATTEMPT rows: each task attempt that started, from
-- its start to its end (NULL while it runs).
SELECT
    'EVENT' AS kind,
    w.PIPELINE_RUN_ID AS pipeline_run_id,
    w.FIRST_CHECK_AT AS began_at,
    t.END_DATE AS ended_at
FROM AUD_GATE_WAITS w
LEFT JOIN AUD_TASK_RUN_LOG t ON t.PIPELINE_RUN_ID = w.PIPELINE_RUN_ID AND t.TASK_ID = w.TASK_ID
WHERE w.WAIT_KIND = 'EVENT' AND w.PIPELINE_RUN_ID IN :run_ids
UNION ALL
SELECT
    'ATTEMPT' AS kind,
    t.PIPELINE_RUN_ID AS pipeline_run_id,
    a.STARTED_AT AS began_at,
    a.ENDED_AT AS ended_at
FROM AUD_TASK_ATTEMPTS a
JOIN AUD_TASK_RUN_LOG t ON t.TASK_RUN_ID = a.TASK_RUN_ID
WHERE t.PIPELINE_RUN_ID IN :run_ids AND a.STARTED_AT IS NOT NULL
