-- When :pipeline_run_id started, and its SLA status so far.
SELECT STARTED_AT AS start_date, SLA_STATUS AS sla_status
FROM AUD_PIPELINE_RUNS
WHERE PIPELINE_RUN_ID = :pipeline_run_id
