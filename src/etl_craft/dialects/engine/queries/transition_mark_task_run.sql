-- Set :task_run_id to :status, as an operator marked it. A marked SUCCESS (:sets_count = 1) gets
-- :rows_written as its ROWS_WRITTEN, NULL unless a row count was stated; other
-- statuses keep the counts the task reported.
UPDATE AUD_TASK_RUN_LOG
SET STATUS = :status, END_DATE = :now, ERROR_MESSAGE = :error_message,
    ROWS_WRITTEN = CASE WHEN :sets_count = 1 THEN :rows_written ELSE ROWS_WRITTEN END
WHERE TASK_RUN_ID = :task_run_id
AND NOT EXISTS (SELECT 1
FROM AUD_TASK_ATTEMPTS a
WHERE a.TASK_RUN_ID = :task_run_id AND a.STATUS IN ('QUEUED', 'CLAIMED', 'RUNNING'))
