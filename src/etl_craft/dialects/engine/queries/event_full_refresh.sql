-- The run's full refresh plan, if any, and the waiting task's code, which the plan may name.
SELECT r.FULL_REFRESH_PLAN AS full_refresh_plan, t.TASK_CODE AS task_code
FROM AUD_PIPELINES_RUN_LOG r JOIN CFG_TASKS t ON t.TASK_ID = :task_id
WHERE r.PIPELINE_RUN_ID = :pipeline_run_id
