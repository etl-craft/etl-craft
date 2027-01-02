-- The latest row of :task_id, in any status, under a run that is not part of a backfill: the
-- task run a gate on the task waits for.
SELECT t.TASK_RUN_ID AS run_id, t.STATUS AS status, t.STARTED_AT AS start_date
FROM AUD_TASK_RUNS t
JOIN AUD_PIPELINE_RUNS r ON r.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
WHERE t.TASK_ID = :task_id AND r.BACKFILL_FLAG = 'N' AND r.TASK_SELECTION IS NULL
ORDER BY t.TASK_RUN_ID DESC
LIMIT 1
