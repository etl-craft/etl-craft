SELECT
    p.PIPELINE_ID AS pipeline_id,
    t.TASK_ID AS task_id,
    p.PROJECT_ID AS project_id,
    pr.PROJECT_CODE AS project_code,
    r.PIPELINE_RUN_ID AS pipeline_run_id,
    r.STARTED_BY_TYPE AS started_by_kind,
    r.TRIGGER_TYPE AS trigger_kind,
    a.TASK_RUN_ID AS task_run_id,
    a.FORCE_FLAG AS force_flag,
    a.RERUN_FLAG AS rerun_flag,
    a.STATUS AS status,
    a.LEASE_OWNER_ID AS owner_id,
    a.SOURCE_COUNT AS source_count,
    a.INSERT_COUNT AS insert_count,
    a.UPDATE_COUNT AS update_count,
    a.DELETE_COUNT AS delete_count,
    a.REJECT_COUNT AS reject_count,
    a.DUPLICATE_COUNT AS duplicate_count,
    a.ERROR_MESSAGE AS error_message,
    a.EXIT_CODE AS exit_code,
    a.PROCESS_ID AS pid,
    a.PROCESS_BIRTH AS process_start,
    a.LOG_SUMMARY AS task_log
FROM AUD_TASK_ATTEMPTS a
JOIN AUD_TASK_RUNS t ON t.TASK_RUN_ID = a.TASK_RUN_ID
JOIN AUD_PIPELINE_RUNS r ON r.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
JOIN CFG_PIPELINES p ON p.PIPELINE_ID = r.PIPELINE_ID
JOIN CFG_PROJECTS pr ON pr.PROJECT_ID = p.PROJECT_ID
WHERE a.ATTEMPT_ID = :attempt_id
FOR UPDATE OF a
