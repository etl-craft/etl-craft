-- Hold :kind for the task run when its pipeline commits positions with the run.
INSERT INTO SYS_HELD_POSITIONS (
    PIPELINE_RUN_ID, TASK_ID, TASK_RUN_ID, POSITION_TYPE, OFFSET_TYPE, POSITION_VALUE,
    CREATED_BY, CREATED_BY_TYPE, CREATED_AT
)
SELECT t.PIPELINE_RUN_ID AS pipeline_run_id, t.TASK_ID AS task_id, t.TASK_RUN_ID AS task_run_id,
       :kind AS kind, :offset_type AS offset_type, :value AS value,
       :actor AS created_by, :actor_kind AS created_by_kind, :now AS created_at
FROM AUD_TASK_RUNS t
JOIN CFG_TASKS k ON k.TASK_ID=t.TASK_ID
JOIN CFG_PIPELINES p ON p.PIPELINE_ID=k.PIPELINE_ID
WHERE t.TASK_RUN_ID=:task_run_id AND p.COMMIT_POSITIONS='RUN'
