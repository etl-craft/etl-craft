-- Persisted pipeline and task gate waits under one exact run.
SELECT TASK_ID AS task_id, FIRST_CHECKED_AT AS first_check_at, NEXT_CHECK_AT AS next_check_at,
       CHECK_COUNT AS looks, WAIT_UNTIL AS wait_until, WAIT_TYPE AS wait_kind,
       SEEN_EVENTS AS observations
FROM SYS_GATE_WAITS WHERE PIPELINE_RUN_ID=:pipeline_run_id ORDER BY COALESCE(TASK_ID,0)
