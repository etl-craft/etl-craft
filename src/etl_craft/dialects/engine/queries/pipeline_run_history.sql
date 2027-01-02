-- Bounded pipeline history, newest first.
SELECT p.PIPELINE_ID AS pipeline_id, p.PIPELINE_CODE AS pipeline_code,
       r.PIPELINE_RUN_ID AS pipeline_run_id, r.RUN_LABEL AS run_label, r.RUN_KEY AS run_key,
       r.TASK_SELECTION AS task_selection, r.EXCLUSIVE_FLAG AS exclusive_run,
       r.TRIGGER_TYPE AS trigger_kind, r.RUN_DATE AS run_date, r.STATUS AS status,
       r.STARTED_AT AS start_date, r.ENDED_AT AS end_date, r.SLA_STATUS AS sla_status,
       r.BACKFILL_FLAG AS backfill,
           r.FULL_REFRESH_FLAG AS full_refresh,
           r.STARTED_BY AS started_by,
           r.STARTED_BY_TYPE AS started_by_kind,
       r.ENDED_BY AS ended_by, r.ENDED_BY_TYPE AS ended_by_kind,
       r.BUNDLE_ID AS bundle_id, r.METADATA_VERSION AS metadata_version
FROM AUD_PIPELINE_RUNS r
JOIN CFG_PIPELINES p ON p.PIPELINE_ID = r.PIPELINE_ID
WHERE r.PIPELINE_ID IN :pipeline_ids
AND (CAST(:run_id AS bigint) IS NULL OR r.PIPELINE_RUN_ID = :run_id)
AND (CAST(:before AS bigint) IS NULL OR r.PIPELINE_RUN_ID < :before)
AND (CAST(:status_filter AS integer) = 0 OR r.STATUS IN :statuses)
AND ((CAST(:pool AS varchar) IS NULL AND CAST(:agent AS varchar) IS NULL
      AND CAST(:failure_class AS varchar) IS NULL)
     OR EXISTS (SELECT 1 FROM AUD_TASK_RUNS l
        JOIN AUD_TASK_ATTEMPTS a ON a.TASK_RUN_ID = l.TASK_RUN_ID
        WHERE l.PIPELINE_RUN_ID = r.PIPELINE_RUN_ID
        AND (CAST(:pool AS varchar) IS NULL OR a.POOL = :pool)
        AND (CAST(:agent AS varchar) IS NULL OR a.LEASE_OWNER_ID = :agent)
        AND (CAST(:failure_class AS varchar) IS NULL
             OR (a.FAILURE_CLASS = :failure_class AND a.STATUS IN ('FAILED',
                 'TIMED_OUT',
                 'LOST')))))
ORDER BY r.PIPELINE_RUN_ID DESC
LIMIT :limit
