SELECT p.PROJECT_ID AS project_id,a.POOL AS pool,a.QUEUED_AT AS queued_at,
RESERVED_CPU AS reserved_cpu,
    RESERVED_MEMORY_MB AS reserved_memory_mb,
    a.ATTEMPT_ID AS attempt_id,
    a.STATUS AS status,
    a.SLOT_TYPE AS slot_kind,
a.LEASE_OWNER_ID AS owner_id, a.CANCEL_REQUESTED_AT AS cancel_requested_at,
a.LEASE_EXPIRES_AT AS lease_expires_at, t.TASK_RUN_ID AS task_run_id,
a.ATTEMPT_NUMBER AS attempt_number, a.PROCESS_ID AS pid, a.PROCESS_BIRTH AS process_start,
a.STARTED_AT AS started_at, r.PIPELINE_RUN_ID AS pipeline_run_id, p.PIPELINE_ID AS pipeline_id,
p.PIPELINE_CODE AS pipeline_code, pr.PROJECT_CODE AS project_code, task.TASK_CODE AS task_code
FROM AUD_TASK_ATTEMPTS a JOIN AUD_TASK_RUNS t ON t.TASK_RUN_ID=a.TASK_RUN_ID
JOIN AUD_PIPELINE_RUNS r ON r.PIPELINE_RUN_ID=t.PIPELINE_RUN_ID
JOIN CFG_PIPELINES p ON p.PIPELINE_ID=r.PIPELINE_ID
JOIN CFG_PROJECTS pr ON pr.PROJECT_ID=p.PROJECT_ID
JOIN CFG_TASKS task ON task.TASK_ID=t.TASK_ID
WHERE (CAST(:owner AS varchar) IS NULL OR a.LEASE_OWNER_ID=:owner)
AND a.STATUS IN ('QUEUED','CLAIMED','RUNNING')
