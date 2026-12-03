-- Each work item's latest status in each of :task_run_ids, as the run grid shows it: a failed
-- reading follows item_summaries (an item its attempt left unfinished reads FAILED).
SELECT i.TASK_RUN_ID AS task_run_id, i.ITEM_KEY AS item_key,
CASE WHEN i.STATUS IN ('FAILED','CANCELLED')
 OR (i.STATUS='RUNNING' AND a.STATUS NOT IN ('CLAIMED','RUNNING'))
 OR (i.STATUS='QUEUED' AND a.STATUS='CANCELLED')
 OR (i.STATUS='CANCEL_REQUESTED' AND a.STATUS NOT IN ('CLAIMED','RUNNING','LOST'))
 THEN 'FAILED' ELSE i.STATUS END AS status
FROM AUD_TASK_ITEMS i JOIN AUD_TASK_ATTEMPTS a ON a.ATTEMPT_ID=i.ATTEMPT_ID
WHERE i.TASK_RUN_ID IN (SELECT CAST(value AS bigint) AS task_run_id FROM json_each(:task_run_ids))
AND NOT EXISTS (SELECT 1 FROM AUD_TASK_ITEMS n WHERE n.TASK_RUN_ID=i.TASK_RUN_ID
AND n.ITEM_KEY=i.ITEM_KEY AND n.ITEM_RECORD_ID>i.ITEM_RECORD_ID)
ORDER BY i.TASK_RUN_ID, i.ITEM_KEY
