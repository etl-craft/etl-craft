-- End :business_rule_run_id with :status at :now.
UPDATE AUD_BUSINESS_RULE_RUNS
SET STATUS = :status, ENDED_AT = :now
WHERE BUSINESS_RULE_RUN_ID = :business_rule_run_id
