-- Event wait durations, pending waits and active attempt spans for the selected runs.
SELECT
    w.WAIT_KIND AS kind,
    w.PIPELINE_RUN_ID AS pipeline_run_id,
    w.FIRST_CHECK_AT AS began_at,
    t.END_DATE AS ended_at,
    w.TASK_ID AS task_id,
    cfg.TASK_CODE AS task_code,
    w.FIRST_CHECK_AT AS first_check_at,
    w.NEXT_CHECK_AT AS next_check_at,
    w.LOOKS AS looks,
    w.WAIT_UNTIL AS wait_until,
    w.WAIT_KIND AS wait_kind,
    w.EVENT_OBSERVATIONS AS observations
FROM AUD_GATE_WAITS w
LEFT JOIN AUD_TASK_RUN_LOG t ON t.PIPELINE_RUN_ID = w.PIPELINE_RUN_ID AND t.TASK_ID = w.TASK_ID
LEFT JOIN CFG_TASKS cfg ON cfg.TASK_ID = w.TASK_ID
WHERE w.PIPELINE_RUN_ID IN :run_ids AND (w.WAIT_KIND = 'EVENT' OR w.NEXT_CHECK_AT IS NOT NULL)
UNION ALL
SELECT
    'ATTEMPT' AS kind,
    t.PIPELINE_RUN_ID AS pipeline_run_id,
    a.STARTED_AT AS began_at,
    a.ENDED_AT AS ended_at,
    NULL AS task_id,
    NULL AS task_code,
    NULL AS first_check_at,
    NULL AS next_check_at,
    NULL AS looks,
    NULL AS wait_until,
    NULL AS wait_kind,
    NULL AS observations
FROM AUD_TASK_ATTEMPTS a
JOIN AUD_TASK_RUN_LOG t ON t.TASK_RUN_ID = a.TASK_RUN_ID
WHERE t.PIPELINE_RUN_ID IN :run_ids AND a.STARTED_AT IS NOT NULL
