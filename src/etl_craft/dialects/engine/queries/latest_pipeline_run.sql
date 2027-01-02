-- The most recently started run of :pipeline_id.
SELECT PIPELINE_RUN_ID AS pipeline_run_id, STATUS AS status, STARTED_AT AS start_date,
       ENDED_AT AS end_date
FROM AUD_PIPELINE_RUNS
WHERE PIPELINE_ID = :pipeline_id
ORDER BY STARTED_AT DESC, PIPELINE_RUN_ID DESC
LIMIT 1
