-- The LOG_SUMMARY of :task_run_id.
SELECT LOG_SUMMARY AS task_log
FROM AUD_TASK_RUNS
WHERE TASK_RUN_ID = :task_run_id
