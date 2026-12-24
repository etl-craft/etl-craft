-- Every alert delivery recorded for these source runs, oldest first.
SELECT d.SOURCE_RUN_ID AS source_run_id,
    d.EVENT_ID AS event_id,
    d.PIPELINE_RUN_ID AS alert_run_id,
    d.TRIGGER AS trigger,
    c.CHANNEL_NAME AS channel,
    d.STATUS AS status,
    d.CREATED_AT AS created_at
FROM ({{alert_delivery_ledger}}) d
JOIN CFG_ALERT_CHANNELS c
ON c.CHANNEL_ID=d.CHANNEL_ID
WHERE d.SOURCE_RUN_ID IN :run_ids
ORDER BY d.CREATED_AT, d.DELIVERY_ID
