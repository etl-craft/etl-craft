-- A task serializes deliveries on its own run and reads the oldest unfinished event.
SELECT a.SOURCE_TASK_ID AS source_task_id, a.SOURCE_ATTEMPT_ID AS source_attempt_id,
       a.SOURCE_RUN_ID AS source_run_id, a.CHANNEL_ID AS channel_id,
       a.EVENT_ID AS event_id, a.TRIGGER AS trigger, a.ENDING_SNAPSHOT AS ending_snapshot
FROM AUD_ALERT_EVENT_DELIVERIES a
WHERE a.TASK_RUN_ID=:task_run_id AND a.PIPELINE_RUN_ID=a.SOURCE_RUN_ID AND a.STATUS='ADMITTED'
AND NOT EXISTS (
    SELECT 1 FROM AUD_ALERT_EVENT_DELIVERIES outcome
    WHERE outcome.CHANNEL_ID=a.CHANNEL_ID AND outcome.EVENT_ID=a.EVENT_ID
      AND outcome.STATUS IN ('SENT', 'FAILED')
)
ORDER BY a.DELIVERY_ID
LIMIT 1
