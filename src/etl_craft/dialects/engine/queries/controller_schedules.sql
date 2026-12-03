-- Active schedule definitions and their latest durable tick, never entire run history.
SELECT p.PROJECT_ID AS project_id, p.PIPELINE_ID AS pipeline_id, p.PIPELINE_CODE AS pipeline_code,
       project.TIMEZONE AS project_timezone,
           project.ALLOWED_AUTO_RESTARTS AS project_allowed,
           p.RUN_SCHEDULE AS run_schedule,
           p.SCHEDULE_TIMEZONE AS schedule_timezone,
       p.CATCHUP AS catchup, p.MAX_CATCHUP_RUNS AS max_catchup_runs,
       p.OVERLAP_POLICY AS overlap_policy, p.SCHEDULE_START_DATE AS schedule_start_date,
       p.CREATE_DATE AS create_date,
       p.CALENDAR_ID AS calendar_id, p.NON_BUSINESS_DAY AS non_business_day,
       (SELECT MAX(tick.run_key) FROM (
            SELECT MAX(r.RUN_KEY) AS run_key FROM AUD_PIPELINES_RUN_LOG r
            WHERE r.PIPELINE_ID=p.PIPELINE_ID AND r.TRIGGER_KIND='SCHEDULE'
            UNION ALL
            SELECT c.LAST_TICK_KEY AS run_key FROM AUD_SCHEDULE_CURSORS c
            WHERE c.PIPELINE_ID=p.PIPELINE_ID
        ) tick) AS last_run_key,
       EXISTS (SELECT 1 FROM AUD_PIPELINES_RUN_LOG a WHERE a.PIPELINE_ID=p.PIPELINE_ID
               AND a.EXCLUSIVE_RUN='Y' AND a.STATUS IN ('QUEUED','IN-PROGRESS')) AS pending,
       project.PROJECT_CODE AS project_code, project.ENVIRONMENT_TYPE AS environment_type,
       p.UPDATED_DATE AS updated_date,
       EXISTS (SELECT 1 FROM AUD_PIPELINE_PAUSES held WHERE held.PIPELINE_ID=p.PIPELINE_ID
               AND held.TASK_ID IS NULL AND held.RESUMED_AT IS NULL) AS paused
FROM CFG_PIPELINES p JOIN CFG_PROJECTS project ON project.PROJECT_ID=p.PROJECT_ID
WHERE p.ACTIVE_FLAG='Y' AND project.ACTIVE_FLAG='Y'
AND (CAST(:pipeline_id AS bigint) IS NULL OR p.PIPELINE_ID=:pipeline_id)
ORDER BY p.PIPELINE_ID
