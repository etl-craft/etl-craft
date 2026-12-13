SELECT DELIVERY_ID AS delivery_id, ATTEMPT_NUMBER AS attempt_number, STATUS AS status,
    CREATED_AT AS created_at, ERROR_CLASS AS error_class
FROM ({{alert_delivery_ledger}}) ledger
WHERE CHANNEL_ID=:channel_id AND EVENT_ID=:event_id AND STATUS<>'ADMITTED'
ORDER BY CREATED_AT, CURRENT_LEDGER, ABS(DELIVERY_ID)
