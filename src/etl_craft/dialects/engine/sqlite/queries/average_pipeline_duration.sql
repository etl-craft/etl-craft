-- The average length in seconds of the runs of :pipeline_id that really ran: finished SUCCESS or
-- FAILED, longer than zero, and not part of a backfill. Skipped and stand-in runs end at once
-- and would make a gate stop waiting far too soon.
SELECT AVG((julianday(ENDED_AT) - julianday(STARTED_AT)) * 86400.0) AS seconds
FROM AUD_PIPELINE_RUNS
WHERE PIPELINE_ID = :pipeline_id AND STATUS IN ('SUCCESS',
    'FAILED') AND BACKFILL_FLAG = 'N' AND TRIGGER_TYPE <> 'STAND_IN'
  AND ENDED_AT > STARTED_AT
