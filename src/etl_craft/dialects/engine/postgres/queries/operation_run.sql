WITH image AS ( {{metadata_capture}} )
-- One run belonging to the requested pipeline, regardless of terminal status.
SELECT p.PIPELINE_ID AS pipeline_id, p.PIPELINE_CODE AS pipeline_code,
       r.PIPELINE_RUN_ID AS pipeline_run_id, r.RUN_LABEL AS run_label, r.RUN_KEY AS run_key,
       r.BUNDLE_ID AS bundle_id, r.METADATA_VERSION AS metadata_version,
       COALESCE(r.METADATA_VERSION <> (SELECT encode(sha256(convert_to(CAST(snapshot AS text),
           'UTF8')),
           'hex')
       FROM image), FALSE) AS newer_metadata_available,
       r.TASK_SELECTION AS task_selection, r.EXCLUSIVE_FLAG AS exclusive_run,
       r.TRIGGER_TYPE AS trigger_kind, r.RUN_DATE AS run_date, r.STATUS AS status,
       r.STARTED_AT AS start_date, r.ENDED_AT AS end_date, r.SLA_STATUS AS sla_status,
       r.BACKFILL_FLAG AS backfill,
           r.FULL_REFRESH_FLAG AS full_refresh,
           r.STARTED_BY AS started_by,
           r.STARTED_BY_TYPE AS started_by_kind,
       r.ENDED_BY AS ended_by, r.ENDED_BY_TYPE AS ended_by_kind
FROM AUD_PIPELINE_RUNS r
JOIN CFG_PIPELINES p ON p.PIPELINE_ID = r.PIPELINE_ID
WHERE r.PIPELINE_ID = :pipeline_id AND r.PIPELINE_RUN_ID = :pipeline_run_id
