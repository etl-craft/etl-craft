-- Prefer the active upstream; later queued or skipped ticks never hide work still running.
-- Queued and backfill runs do not block a gate.
SELECT PIPELINE_RUN_ID AS run_id, STATUS AS status, STARTED_AT AS start_date
FROM AUD_PIPELINE_RUNS
WHERE TASK_SELECTION IS NULL
    AND PIPELINE_ID = :pipeline_id
    AND BACKFILL_FLAG = 'N'
    AND STATUS <> 'QUEUED'
ORDER BY CASE WHEN STATUS='IN_PROGRESS' THEN 0 ELSE 1 END, STARTED_AT DESC, PIPELINE_RUN_ID DESC
LIMIT 1
