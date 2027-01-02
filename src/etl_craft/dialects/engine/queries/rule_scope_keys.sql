-- The keys that one rule flagged in the exact upstream run and target when it last ran there.
-- A flag that a later run's rules ended still holds for the run that recorded it.
SELECT DISTINCT x.FLAGGED_KEY AS rule_key
FROM AUD_BUSINESS_RULE_FLAGS x
JOIN AUD_BUSINESS_RULE_RUNS r ON r.BUSINESS_RULE_RUN_ID=x.BUSINESS_RULE_RUN_ID
JOIN AUD_TASK_RUNS t ON t.TASK_RUN_ID=r.TASK_RUN_ID
WHERE t.PIPELINE_RUN_ID=:pipeline_run_id AND t.TASK_ID=:task_id
AND x.BUSINESS_RULE_ID=:rule_id AND (x.ACTIVE_FLAG='Y' OR x.ENDED_AT > r.ENDED_AT)
AND x.STATUS=:rule_type
AND x.TARGET_SCHEMA_NAME=:schema_name AND x.TARGET_TABLE_NAME=:table_name
AND COALESCE(x.TARGET_CATALOG_NAME,'')=:catalog_name
