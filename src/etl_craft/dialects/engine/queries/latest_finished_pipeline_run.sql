-- The latest run of :pipeline_id that finished by :ended_by and is not part of a backfill, and
-- whether any of its tasks wrote rows (see latest_finished_task_run.sql).
SELECT r.PIPELINE_RUN_ID AS run_id,
    r.STATUS AS status,
    r.OUTPUT_REVISION AS revision,
    r.PIPELINE_RUN_ID AS pipeline_run_id,
       CASE WHEN EXISTS (
           SELECT 1 FROM AUD_TASK_RUNS t
           WHERE t.PIPELINE_RUN_ID = r.PIPELINE_RUN_ID
             AND t.ROWS_WRITTEN > 0
       ) THEN 1 ELSE 0 END AS has_data
FROM AUD_PIPELINE_RUNS r
WHERE r.PIPELINE_ID = :pipeline_id
  AND r.STATUS IN ('SUCCESS', 'FAILED', 'SKIPPED', 'CANCELLED')
  AND r.ENDED_AT <= :ended_by
  AND r.BACKFILL_FLAG = 'N' AND r.TASK_SELECTION IS NULL
ORDER BY r.PIPELINE_RUN_ID DESC
LIMIT 1
