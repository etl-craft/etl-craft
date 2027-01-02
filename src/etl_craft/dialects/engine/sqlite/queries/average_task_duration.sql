-- The average length in seconds of the rows of :task_id that really ran: finished SUCCESS or
-- FAILED, longer than zero, and not under a backfill run.
SELECT AVG((julianday(t.ENDED_AT) - julianday(t.STARTED_AT)) * 86400.0) AS seconds
FROM AUD_TASK_RUNS t
JOIN AUD_PIPELINE_RUNS r ON r.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
WHERE t.TASK_ID = :task_id AND t.STATUS IN ('SUCCESS',
    'FAILED') AND r.BACKFILL_FLAG = 'N' AND r.TRIGGER_TYPE <> 'STAND_IN'
  AND t.ENDED_AT > t.STARTED_AT
