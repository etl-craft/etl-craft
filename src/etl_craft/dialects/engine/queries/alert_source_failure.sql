-- The source run's latest ended attempt that failed, timed out or was lost, for the alert handoff.
SELECT t.TASK_CODE AS task_code, a.ATTEMPT_ID AS attempt_id, a.ATTEMPT_NUMBER AS attempt_number,
       a.STATUS AS status, a.FAILURE_CLASS AS failure_class, a.FAILURE_CODE AS failure_code,
       COALESCE(a.LAST_ERROR_ERROR_CLASS, a.FIRST_ERROR_ERROR_CLASS) AS error_class
FROM AUD_TASK_RUN_LOG r
JOIN AUD_TASK_ATTEMPTS a ON a.TASK_RUN_ID = r.TASK_RUN_ID
JOIN CFG_TASKS t ON t.TASK_ID = r.TASK_ID
WHERE r.PIPELINE_RUN_ID = :source_run_id AND a.STATUS IN ('FAILED', 'TIMED_OUT', 'LOST')
ORDER BY a.ATTEMPT_ID DESC
LIMIT 1
