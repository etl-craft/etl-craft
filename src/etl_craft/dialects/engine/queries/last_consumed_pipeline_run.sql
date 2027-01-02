-- The upstream run :dependency_id, a pipeline dependency, last consumed: its latest log row.
SELECT CONSUMED_PIPELINE_RUN_ID AS run_id, CONSUMED_REVISION AS revision
FROM AUD_CONSUMED_RUNS
WHERE PIPELINE_DEPENDENCY_ID = :dependency_id
ORDER BY CONSUMED_RUN_ID DESC
LIMIT 1
