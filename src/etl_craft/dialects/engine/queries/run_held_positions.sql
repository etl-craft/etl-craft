-- A run's held source positions with their task codes, for the run view.
SELECT t.TASK_CODE AS task_code, h.POSITION_TYPE AS kind, h.OFFSET_TYPE AS offset_type,
    h.POSITION_VALUE AS value,
       h.CREATED_AT AS held_at
FROM SYS_HELD_POSITIONS h
JOIN CFG_TASKS t ON t.TASK_ID = h.TASK_ID
WHERE h.PIPELINE_RUN_ID = :run_id
ORDER BY h.HELD_POSITION_ID
