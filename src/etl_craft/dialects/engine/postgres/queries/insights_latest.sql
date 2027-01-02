-- The newest runs of each of the project's pipelines started in the window: one bounded index
-- range of (PIPELINE_ID, STARTED_AT) per pipeline.
SELECT p.PIPELINE_ID AS pipeline_id, r.pipeline_run_id AS pipeline_run_id, r.status AS status,
       r.sla_status AS sla_status, r.start_date AS start_date, r.end_date AS end_date,
       r.trigger_kind AS trigger_kind
FROM CFG_PIPELINES p
CROSS JOIN LATERAL (
    SELECT newest.PIPELINE_RUN_ID AS pipeline_run_id, newest.STATUS AS status,
           newest.SLA_STATUS AS sla_status, newest.STARTED_AT AS start_date,
           newest.ENDED_AT AS end_date, newest.TRIGGER_TYPE AS trigger_kind
    FROM AUD_PIPELINE_RUNS newest
    WHERE newest.PIPELINE_ID = p.PIPELINE_ID
      AND newest.STARTED_AT >= :window_start AND newest.STARTED_AT < :window_end
    ORDER BY newest.STARTED_AT DESC LIMIT :limit
) r
WHERE p.PROJECT_ID = :project_id
