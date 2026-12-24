-- Terminal runs of the project's pipelines started in [:window_start, :window_end).
SELECT r.PIPELINE_ID AS pipeline_id, r.PIPELINE_RUN_ID AS pipeline_run_id,
       r.START_DATE AS start_date, r.END_DATE AS end_date,
       r.STATUS AS status, r.SLA_STATUS AS sla_status
FROM CFG_PIPELINES p
JOIN AUD_PIPELINES_RUN_LOG r ON r.PIPELINE_ID = p.PIPELINE_ID
 AND r.START_DATE >= :window_start AND r.START_DATE < :window_end
WHERE p.PROJECT_ID = :project_id
 AND r.END_DATE IS NOT NULL
 AND r.STATUS IN ('SUCCESS', 'FAILED', 'CANCELLED', 'SKIPPED')
