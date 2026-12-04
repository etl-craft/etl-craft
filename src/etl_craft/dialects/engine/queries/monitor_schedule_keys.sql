-- Monitor: scheduled runs whose tick is at or after the earliest tick checked. Keys are
-- schedule:<UTC ISO instant>, so byte order is time order.
SELECT r.PIPELINE_ID AS pipeline_id, r.RUN_KEY AS run_key, 'N' AS handled
FROM AUD_PIPELINES_RUN_LOG r
WHERE r.TRIGGER_KIND='SCHEDULE' AND r.RUN_KEY >= :first_key
UNION ALL
-- The last tick each schedule handled without a run (overlapped or missed): every tick at or
-- before it was decided, not missed.
SELECT c.PIPELINE_ID AS pipeline_id, c.LAST_TICK_KEY AS run_key, 'Y' AS handled
FROM AUD_SCHEDULE_CURSORS c
