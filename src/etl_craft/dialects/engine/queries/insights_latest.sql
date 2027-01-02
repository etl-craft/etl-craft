-- The newest runs of each of the project's pipelines started in the window.
SELECT r.PIPELINE_ID AS pipeline_id, r.PIPELINE_RUN_ID AS pipeline_run_id, r.STATUS AS status,
       r.SLA_STATUS AS sla_status, r.STARTED_AT AS start_date, r.ENDED_AT AS end_date,
       r.TRIGGER_TYPE AS trigger_kind
FROM CFG_PIPELINES p
JOIN AUD_PIPELINE_RUNS r ON r.PIPELINE_ID = p.PIPELINE_ID
WHERE p.PROJECT_ID = :project_id AND r.PIPELINE_RUN_ID IN (
    SELECT newest.PIPELINE_RUN_ID FROM AUD_PIPELINE_RUNS newest
    WHERE newest.PIPELINE_ID = p.PIPELINE_ID
      AND newest.STARTED_AT >= :window_start AND newest.STARTED_AT < :window_end
    ORDER BY newest.STARTED_AT DESC, newest.PIPELINE_RUN_ID DESC LIMIT :limit
)
