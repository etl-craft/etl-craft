-- Each whole run with each end alert (an ALERT task without a RUN_CONDITION) of its pipeline,
-- and that alert's deliveries for the run, oldest first; an admitted alert run that failed or
-- was cancelled counts as a failed delivery.
SELECT r.PIPELINE_RUN_ID AS run_id,
    r.STATUS AS run_status,
    r.END_DATE AS end_date,
    k.TASK_CODE AS task_code,
    CASE
    WHEN d.STATUS='ADMITTED' AND a.STATUS IN ('FAILED', 'CANCELLED') THEN 'FAILED'
    ELSE d.STATUS END AS status,
    d.CREATED_AT AS created_at
FROM AUD_PIPELINES_RUN_LOG r
JOIN CFG_TASKS k
ON k.PIPELINE_ID=r.PIPELINE_ID
LEFT JOIN AUD_ALERT_DELIVERIES d
ON d.SOURCE_RUN_ID=r.PIPELINE_RUN_ID
    AND d.EVENT_ID LIKE 'task:' || CAST(k.TASK_ID AS VARCHAR(20)) || ':%'
LEFT JOIN AUD_PIPELINES_RUN_LOG a
ON a.PIPELINE_RUN_ID=d.PIPELINE_RUN_ID
WHERE r.PIPELINE_RUN_ID IN :run_ids AND r.TASK_SELECTION IS NULL
    AND k.HANDLER='ALERT' AND k.ACTIVE_FLAG='Y' AND COALESCE(TRIM(k.RUN_CONDITION),'')=''
ORDER BY r.PIPELINE_RUN_ID, k.TASK_CODE, d.DELIVERY_ID
