-- Monitor: active runs, and runs that ended in the window failed or past their SLA.
SELECT r.PIPELINE_RUN_ID AS pipeline_run_id, r.PIPELINE_ID AS pipeline_id, r.STATUS AS status,
       r.START_DATE AS start_date, r.END_DATE AS end_date, r.RUN_KEY AS run_key,
       r.TRIGGER_KIND AS trigger_kind, r.SLA_STATUS AS sla_status,
       r.SLA_BREACHED_AT AS sla_breached_at, r.TASK_SELECTION AS task_selection,
       p.PIPELINE_CODE AS pipeline_code, p.SLA_IN_HOURS AS sla_in_hours,
       project.PROJECT_CODE AS project_code, project.ENVIRONMENT_TYPE AS environment_type,
       (SELECT whole.PIPELINE_RUN_ID FROM AUD_PIPELINES_RUN_LOG whole
        WHERE whole.PIPELINE_ID=r.PIPELINE_ID AND whole.TASK_SELECTION IS NULL
        ORDER BY whole.PIPELINE_RUN_ID DESC LIMIT 1) AS latest_whole_run_id,
       (SELECT COUNT(*)
       FROM AUD_TASK_RUN_LOG t
       JOIN AUD_TASK_ATTEMPTS a
       ON a.TASK_RUN_ID=t.TASK_RUN_ID
        WHERE t.PIPELINE_RUN_ID=r.PIPELINE_RUN_ID AND a.STATUS IN ('CLAIMED',
            'RUNNING')) AS running_attempts,
       (SELECT MIN(a.QUEUED_AT)
       FROM AUD_TASK_RUN_LOG t
       JOIN AUD_TASK_ATTEMPTS a
       ON a.TASK_RUN_ID=t.TASK_RUN_ID
        WHERE t.PIPELINE_RUN_ID=r.PIPELINE_RUN_ID AND a.STATUS='QUEUED') AS queued_since,
       (SELECT MIN(w.FIRST_CHECK_AT) FROM AUD_GATE_WAITS w
        WHERE w.PIPELINE_RUN_ID=r.PIPELINE_RUN_ID AND w.NEXT_CHECK_AT IS NOT NULL) AS gate_since
FROM AUD_PIPELINES_RUN_LOG r
JOIN CFG_PIPELINES p ON p.PIPELINE_ID=r.PIPELINE_ID
JOIN CFG_PROJECTS project ON project.PROJECT_ID=p.PROJECT_ID
WHERE project.ACTIVE_FLAG='Y'
AND (r.STATUS IN ('QUEUED','IN-PROGRESS')
     OR (r.END_DATE IS NOT NULL AND r.END_DATE >= :window_start
         AND (r.STATUS='FAILED' OR r.SLA_STATUS='BREACHED')))
