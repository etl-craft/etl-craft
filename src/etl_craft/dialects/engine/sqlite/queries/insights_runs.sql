-- Runs of the project's pipelines started in [:window_start, :window_end), grouped by pipeline,
-- UTC day, status and SLA result, with the durations of those that ended. A duration leaves out
-- the time the run waited for event deliveries.
SELECT x.pipeline_id AS pipeline_id, x.day AS day, x.status AS status,
       x.sla_status AS sla_status, COUNT(*) AS runs, COUNT(x.end_date) AS ended,
       SUM(x.seconds) AS seconds, MAX(x.seconds) AS longest
FROM (
 SELECT r.PIPELINE_ID AS pipeline_id, date(r.START_DATE) AS day,
        r.STATUS AS status, r.SLA_STATUS AS sla_status, r.END_DATE AS end_date,
        MAX(0, (julianday(r.END_DATE) - julianday(r.START_DATE)) * 86400.0 - COALESCE((
         SELECT SUM((julianday(COALESCE(t.END_DATE, r.END_DATE)) - julianday(w.FIRST_CHECK_AT))
          * 86400.0)
         FROM AUD_GATE_WAITS w
         LEFT JOIN AUD_TASK_RUN_LOG t
          ON t.PIPELINE_RUN_ID = w.PIPELINE_RUN_ID AND t.TASK_ID = w.TASK_ID
         WHERE w.PIPELINE_RUN_ID = r.PIPELINE_RUN_ID AND w.WAIT_KIND = 'EVENT'
        ), 0)) AS seconds
 FROM CFG_PIPELINES p
 JOIN AUD_PIPELINES_RUN_LOG r ON r.PIPELINE_ID = p.PIPELINE_ID
  AND r.START_DATE >= :window_start AND r.START_DATE < :window_end
 WHERE p.PROJECT_ID = :project_id
) x
GROUP BY x.pipeline_id, x.day, x.status, x.sla_status
