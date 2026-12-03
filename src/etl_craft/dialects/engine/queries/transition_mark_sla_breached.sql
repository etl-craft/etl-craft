-- Mark :pipeline_run_id BREACHED at :now while it is still going and its SLA is undecided:
-- a run reopened after it ended within its SLA keeps MET.
UPDATE AUD_PIPELINES_RUN_LOG
SET SLA_STATUS = 'BREACHED', SLA_BREACHED_AT = :now
WHERE PIPELINE_RUN_ID = :pipeline_run_id AND STATUS = 'IN-PROGRESS'
  AND SLA_STATUS IS NULL
