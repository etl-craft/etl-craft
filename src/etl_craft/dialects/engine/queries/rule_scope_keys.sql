-- The keys that one rule flagged in the exact upstream run and target when it last ran there.
-- A flag that a later run's rules ended still holds for the run that recorded it.
SELECT DISTINCT x.BUSINESS_RULE_KEY AS rule_key
FROM AUD_BUSINESS_RULES_RESULTS x
JOIN AUD_BUSINESS_RULES_RUN_LOG r ON r.BUSINESS_RULE_RUN_ID=x.BUSINESS_RULE_RUN_ID
JOIN AUD_TASK_RUN_LOG t ON t.TASK_RUN_ID=r.TASK_RUN_ID
WHERE t.PIPELINE_RUN_ID=:pipeline_run_id AND t.TASK_ID=:task_id
AND x.BUSINESS_RULE_ID=:rule_id AND (x.ACTIVE_FLAG='Y' OR x.END_DATE > r.END_DATE)
AND x.STATUS=:rule_type
AND x.TARGET_SCHEMA_NAME=:schema_name AND x.TARGET_TABLE_NAME=:table_name
AND COALESCE(x.TARGET_CATALOG_NAME,'')=:catalog_name
