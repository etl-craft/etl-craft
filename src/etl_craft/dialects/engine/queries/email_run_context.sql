SELECT RUN_DATE AS logical_date, STARTED_AT AS start_date, ENDED_AT AS end_date,
STATUS AS status FROM AUD_PIPELINE_RUNS WHERE PIPELINE_RUN_ID = :pipeline_run_id
