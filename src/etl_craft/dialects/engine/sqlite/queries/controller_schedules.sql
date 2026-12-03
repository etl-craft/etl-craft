-- Active schedule definitions and their latest durable tick, never entire run history.
SELECT p.PROJECT_ID AS project_id, p.PIPELINE_ID AS pipeline_id, p.PIPELINE_CODE AS pipeline_code,
       (SELECT pause.RESUMED_AT
       FROM AUD_PIPELINE_PAUSES pause
       WHERE pause.PIPELINE_ID=p.PIPELINE_ID
           AND pause.TASK_ID IS NULL
           AND pause.RESUMED_AT IS NOT NULL
       ORDER BY pause.RESUMED_AT DESC
       LIMIT 1) AS resumed_at,
       project.TIMEZONE AS project_timezone,
           project.ALLOWED_AUTO_RESTARTS AS project_allowed,
           CASE
           WHEN :reparse_required THEN json_extract(old.value, '$.run_schedule')
           ELSE p.RUN_SCHEDULE END AS run_schedule,
           CASE
           WHEN :reparse_required THEN json_extract(old.value, '$.schedule_timezone')
           ELSE p.SCHEDULE_TIMEZONE END AS schedule_timezone,
       CASE
           WHEN :reparse_required THEN json_extract(old.value, '$.catchup')
           ELSE p.CATCHUP END AS catchup,
           CASE
           WHEN :reparse_required THEN json_extract(old.value, '$.max_catchup_runs')
           ELSE p.MAX_CATCHUP_RUNS END AS max_catchup_runs,
       CASE
           WHEN :reparse_required THEN json_extract(old.value, '$.overlap_policy')
           ELSE p.OVERLAP_POLICY END AS overlap_policy,
           CASE
           WHEN :reparse_required THEN json_extract(old.value, '$.schedule_start_date')
           ELSE p.SCHEDULE_START_DATE END AS schedule_start_date,
       CASE
           WHEN :reparse_required THEN json_extract(old.value, '$.create_date')
           ELSE p.CREATE_DATE END AS create_date,
       CASE
           WHEN :reparse_required THEN json_extract(old.value, '$.calendar_id')
           ELSE p.CALENDAR_ID END AS calendar_id,
           CASE
           WHEN :reparse_required THEN json_extract(old.value, '$.non_business_day')
           ELSE p.NON_BUSINESS_DAY END AS non_business_day,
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
       CASE
           WHEN :reparse_required THEN json_extract(old.value, '$.updated_date')
           ELSE p.UPDATED_DATE END AS updated_date,
       EXISTS (SELECT 1 FROM AUD_PIPELINE_PAUSES held WHERE held.PIPELINE_ID=p.PIPELINE_ID
               AND held.TASK_ID IS NULL AND held.RESUMED_AT IS NULL) AS paused
FROM CFG_PIPELINES p JOIN CFG_PROJECTS project ON project.PROJECT_ID=p.PROJECT_ID

LEFT JOIN AUD_PIPELINE_REPARSES good
ON good.REPARSE_ID=(SELECT MAX(r.REPARSE_ID)
FROM AUD_PIPELINE_REPARSES r
WHERE r.PIPELINE_ID=p.PIPELINE_ID AND r.STATUS='SUCCESS' AND :reparse_required)
LEFT JOIN AUD_PIPELINE_REPARSES image ON image.REPARSE_ID=good.SNAPSHOT_REPARSE_ID
LEFT JOIN json_each(COALESCE(good.METADATA_SNAPSHOT, image.METADATA_SNAPSHOT),
    '$.CFG_PIPELINES.rows') old
ON CAST(json_extract(old.value, '$.pipeline_id') AS bigint)=p.PIPELINE_ID
WHERE p.ACTIVE_FLAG='Y' AND project.ACTIVE_FLAG='Y'
AND (CAST(:pipeline_id AS bigint) IS NULL OR p.PIPELINE_ID=:pipeline_id)
AND (NOT :reparse_required
    OR (good.REPARSE_ID IS NOT NULL AND (p.BLOCK_ON_REPARSE_ERROR='N' OR (SELECT latest.STATUS
FROM AUD_PIPELINE_REPARSES latest
WHERE latest.PIPELINE_ID=p.PIPELINE_ID
ORDER BY latest.REPARSE_ID DESC
LIMIT 1)='SUCCESS')))
ORDER BY p.PIPELINE_ID
