-- Business-rule runs within runs started in the window, per pipeline and rule: runs, failures,
-- table-rule passes and the rows each rule flagged.
SELECT r.PIPELINE_ID AS pipeline_id,
    b.BUSINESS_RULE_ID AS rule_id,
    b.RULE_NAME AS rule_name,
       COUNT(*) AS runs, SUM(CASE WHEN br.STATUS = 'FAILED' THEN 1 ELSE 0 END) AS failed,
       SUM(CASE WHEN br.PASSED_FLAG = 'Y' THEN 1 ELSE 0 END) AS passed,
       SUM(CASE WHEN br.PASSED_FLAG = 'N' THEN 1 ELSE 0 END) AS not_passed,
       SUM((SELECT COUNT(DISTINCT x.FLAGGED_KEY) FROM AUD_BUSINESS_RULE_FLAGS x
            WHERE x.BUSINESS_RULE_RUN_ID = br.BUSINESS_RULE_RUN_ID)) AS flagged_rows
FROM CFG_PIPELINES p
JOIN AUD_PIPELINE_RUNS r ON r.PIPELINE_ID = p.PIPELINE_ID
 AND r.STARTED_AT >= :window_start AND r.STARTED_AT < :window_end
JOIN AUD_TASK_RUNS t ON t.PIPELINE_RUN_ID = r.PIPELINE_RUN_ID
JOIN AUD_BUSINESS_RULE_RUNS br ON br.TASK_RUN_ID = t.TASK_RUN_ID
JOIN CFG_BUSINESS_RULES b ON b.BUSINESS_RULE_ID = br.BUSINESS_RULE_ID
WHERE p.PROJECT_ID = :project_id
GROUP BY r.PIPELINE_ID, b.BUSINESS_RULE_ID, b.RULE_NAME
