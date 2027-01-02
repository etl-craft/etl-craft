-- Terminal runs of the project's pipelines started in [:window_start, :window_end).
SELECT r.PIPELINE_ID AS pipeline_id, r.PIPELINE_RUN_ID AS pipeline_run_id,
       r.STARTED_AT AS start_date, r.ENDED_AT AS end_date,
       r.STATUS AS status, r.SLA_STATUS AS sla_status
FROM CFG_PIPELINES p
JOIN AUD_PIPELINE_RUNS r ON r.PIPELINE_ID = p.PIPELINE_ID
 AND r.STARTED_AT >= :window_start AND r.STARTED_AT < :window_end
WHERE p.PROJECT_ID = :project_id
 AND r.ENDED_AT IS NOT NULL
 AND r.STATUS IN ('SUCCESS', 'FAILED', 'CANCELLED', 'SKIPPED')
