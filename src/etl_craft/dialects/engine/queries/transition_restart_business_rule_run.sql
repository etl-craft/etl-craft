-- Start another attempt of :business_rule_run_id.
UPDATE AUD_BUSINESS_RULE_RUNS
SET STATUS = 'IN_PROGRESS',
    STARTED_AT = :now,
    ENDED_AT = NULL,
    PASSED_FLAG=NULL,
    OBSERVED=NULL,
    DETAIL=NULL
WHERE BUSINESS_RULE_RUN_ID = :business_rule_run_id
