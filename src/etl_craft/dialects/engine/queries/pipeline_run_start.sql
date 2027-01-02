-- When :pipeline_run_id started.
SELECT STARTED_AT AS start_date
FROM AUD_PIPELINE_RUNS
WHERE PIPELINE_RUN_ID = :pipeline_run_id
