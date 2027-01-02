-- Indexed top-N history for each active definition.
SELECT pr.RUN_LABEL AS run_label,
    r.TASK_RUN_LABEL AS task_run_label,
    r.TASK_RUN_ID AS task_run_id,
    r.TASK_ID AS task_id,
    r.PIPELINE_RUN_ID AS pipeline_run_id,
    r.STATUS AS status,
       COALESCE((SELECT i.FROM_STATUS FROM AUD_RUN_INTERVENTIONS i
        WHERE i.PIPELINE_RUN_ID=r.PIPELINE_RUN_ID AND i.TASK_ID=r.TASK_ID
        AND i.FROM_STATUS IN ('SUCCESS','FAILED','CANCELLED')
        ORDER BY i.INTERVENTION_ID LIMIT 1), r.STATUS) AS first_status,
       CASE WHEN pr.BACKFILL_FLAG = 'Y' THEN 'BACKFILL'
            WHEN pr.TRIGGER_TYPE = 'SCHEDULE' THEN 'SCHEDULED' ELSE 'OTHER' END AS run_kind,
       r.ATTEMPT_COUNT AS attempts, r.STARTED_AT AS "start", r.ENDED_AT AS "end",
       r.SOURCE_COUNT AS source_count, r.ROWS_WRITTEN AS rows_written,
       r.INSERT_COUNT AS insert_count, r.UPDATE_COUNT AS update_count,
       r.DELETE_COUNT AS delete_count,
           r.REJECT_COUNT AS reject_count,
           r.DUPLICATE_COUNT AS duplicate_count,
       r.WATERMARK_FROM AS watermark_from, r.WATERMARK_TO AS watermark_to,
       r.ERROR_MESSAGE AS error_message,
       (SELECT 1 AS has_item
       FROM AUD_TASK_ITEMS i
       WHERE i.TASK_RUN_ID=r.TASK_RUN_ID
       LIMIT 1) AS has_items
FROM CFG_TASKS t
JOIN CFG_PIPELINES p ON p.PIPELINE_ID = t.PIPELINE_ID
CROSS JOIN LATERAL (
    SELECT * FROM AUD_TASK_RUNS
    WHERE TASK_ID = t.TASK_ID ORDER BY TASK_RUN_ID DESC LIMIT :limit
) r
JOIN AUD_PIPELINE_RUNS pr ON pr.PIPELINE_RUN_ID = r.PIPELINE_RUN_ID
WHERE t.ACTIVE_FLAG = 'Y' AND p.ACTIVE_FLAG = 'Y' AND p.PROJECT_ID=:project_id
ORDER BY r.TASK_ID, r.PIPELINE_RUN_ID DESC
