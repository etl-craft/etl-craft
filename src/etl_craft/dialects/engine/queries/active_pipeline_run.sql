-- The IN_PROGRESS whole-pipeline run of :pipeline_id, if any.
SELECT PIPELINE_RUN_ID AS pipeline_run_id
FROM AUD_PIPELINE_RUNS
WHERE TASK_SELECTION IS NULL AND PIPELINE_ID = :pipeline_id AND STATUS = 'IN_PROGRESS'
