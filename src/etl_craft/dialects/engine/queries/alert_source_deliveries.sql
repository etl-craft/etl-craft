-- Every alert delivery recorded for these source runs, oldest first; an admitted alert run
-- that failed or was cancelled counts as a failed delivery.
SELECT d.SOURCE_RUN_ID AS source_run_id,
    d.EVENT_ID AS event_id,
    d.PIPELINE_RUN_ID AS alert_run_id,
    d.TRIGGER AS trigger,
    c.CHANNEL_NAME AS channel,
    CASE
    WHEN d.CURRENT_LEDGER=0 AND d.STATUS='ADMITTED'
    AND a.STATUS IN ('FAILED', 'CANCELLED') THEN 'FAILED'
    ELSE d.STATUS END AS status,
    d.CREATED_AT AS created_at
FROM ({{alert_delivery_ledger}}) d
JOIN AUD_PIPELINES_RUN_LOG a
ON a.PIPELINE_RUN_ID=d.PIPELINE_RUN_ID
JOIN CFG_ALERT_CHANNELS c
ON c.CHANNEL_ID=d.CHANNEL_ID
WHERE d.SOURCE_RUN_ID IN :run_ids
ORDER BY d.CREATED_AT, d.CURRENT_LEDGER, ABS(d.DELIVERY_ID)
