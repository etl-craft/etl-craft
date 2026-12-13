-- Old history retains its public IDs. The new ledger uses the negative ID namespace.
SELECT DELIVERY_ID AS delivery_id, CHANNEL_ID AS channel_id,
       PIPELINE_RUN_ID AS pipeline_run_id, SOURCE_RUN_ID AS source_run_id,
       SOURCE_TASK_ID AS source_task_id, SOURCE_ATTEMPT_ID AS source_attempt_id,
       TASK_RUN_ID AS task_run_id, EVENT_ID AS event_id, TRIGGER AS trigger,
       ATTEMPT_NUMBER AS attempt_number, STATUS AS status, STATUS_CODE AS status_code,
       ERROR_CLASS AS error_class, CREATED_AT AS created_at, 0 AS current_ledger
FROM AUD_ALERT_DELIVERIES
UNION ALL
SELECT -DELIVERY_ID AS delivery_id, CHANNEL_ID AS channel_id,
       PIPELINE_RUN_ID AS pipeline_run_id, SOURCE_RUN_ID AS source_run_id,
       SOURCE_TASK_ID AS source_task_id, SOURCE_ATTEMPT_ID AS source_attempt_id,
       TASK_RUN_ID AS task_run_id, EVENT_ID AS event_id, TRIGGER AS trigger,
       ATTEMPT_NUMBER AS attempt_number, STATUS AS status, STATUS_CODE AS status_code,
       ERROR_CLASS AS error_class, CREATED_AT AS created_at, 1 AS current_ledger
FROM AUD_ALERT_EVENT_DELIVERIES
