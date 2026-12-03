-- Each work item's latest status in each of :task_run_ids, as the run grid shows it: a failed
-- reading follows item_summaries (an item its attempt left unfinished reads FAILED).
SELECT i.TASK_RUN_ID AS task_run_id, i.ITEM_KEY AS item_key,
CASE WHEN i.STATUS IN ('FAILED','CANCELLED')
 OR (i.STATUS='RUNNING' AND a.STATUS NOT IN ('CLAIMED','RUNNING'))
 OR (i.STATUS='QUEUED' AND a.STATUS='CANCELLED')
 OR (i.STATUS='CANCEL_REQUESTED' AND a.STATUS NOT IN ('CLAIMED','RUNNING','LOST'))
 THEN 'FAILED' ELSE i.STATUS END AS status
FROM (SELECT DISTINCT CAST(value AS bigint) AS task_run_id
      FROM jsonb_array_elements_text(CAST(:task_run_ids AS jsonb))) selected
CROSS JOIN LATERAL (
    SELECT DISTINCT ON (item.ITEM_KEY) item.* FROM AUD_TASK_ITEMS item
    WHERE item.TASK_RUN_ID=selected.task_run_id
    ORDER BY item.ITEM_KEY, item.ITEM_RECORD_ID DESC
) i
JOIN AUD_TASK_ATTEMPTS a ON a.ATTEMPT_ID=i.ATTEMPT_ID
ORDER BY i.TASK_RUN_ID, i.ITEM_KEY
