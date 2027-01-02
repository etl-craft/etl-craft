-- Runs of the project's pipelines started in [:window_start, :window_end), grouped by pipeline,
-- UTC day, status and SLA result, with the durations of those that ended. A duration leaves out
-- the time the run waited for event deliveries.
SELECT x.pipeline_id AS pipeline_id, x.day AS day, x.status AS status,
       x.sla_status AS sla_status, COUNT(*) AS runs, COUNT(x.end_date) AS ended,
       SUM(x.seconds) AS seconds, MAX(x.seconds) AS longest
FROM (
 SELECT r.PIPELINE_ID AS pipeline_id, (r.STARTED_AT AT TIME ZONE 'UTC')::date AS day,
        r.STATUS AS status, r.SLA_STATUS AS sla_status, r.ENDED_AT AS end_date,
        CASE WHEN r.ENDED_AT IS NOT NULL THEN GREATEST(0,
         EXTRACT(EPOCH FROM (r.ENDED_AT - r.STARTED_AT)) - COALESCE((
         SELECT SUM(EXTRACT(EPOCH FROM (COALESCE(t.ENDED_AT, r.ENDED_AT) - w.FIRST_CHECKED_AT)))
         FROM SYS_GATE_WAITS w
         LEFT JOIN AUD_TASK_RUNS t
          ON t.PIPELINE_RUN_ID = w.PIPELINE_RUN_ID AND t.TASK_ID = w.TASK_ID
         WHERE w.PIPELINE_RUN_ID = r.PIPELINE_RUN_ID AND w.WAIT_TYPE = 'EVENT'
        ), 0)) END AS seconds
 FROM CFG_PIPELINES p
 JOIN AUD_PIPELINE_RUNS r ON r.PIPELINE_ID = p.PIPELINE_ID
  AND r.STARTED_AT >= :window_start AND r.STARTED_AT < :window_end
 WHERE p.PROJECT_ID = :project_id
) x
GROUP BY x.pipeline_id, x.day, x.status, x.sla_status
