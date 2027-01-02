-- Rule runs within runs started in the window, with any value a table rule observed.
SELECT r.PIPELINE_ID AS pipeline_id,
    b.BUSINESS_RULE_ID AS rule_id,
    r.PIPELINE_RUN_ID AS pipeline_run_id,
       br.BUSINESS_RULE_RUN_ID AS rule_run_id,
       br.ENDED_AT AS observed_at, br.PASSED_FLAG AS passed, br.OBSERVED AS observed
FROM CFG_PIPELINES p
JOIN AUD_PIPELINE_RUNS r ON r.PIPELINE_ID = p.PIPELINE_ID
 AND r.STARTED_AT >= :window_start AND r.STARTED_AT < :window_end
JOIN AUD_TASK_RUNS t ON t.PIPELINE_RUN_ID = r.PIPELINE_RUN_ID
JOIN AUD_BUSINESS_RULE_RUNS br ON br.TASK_RUN_ID = t.TASK_RUN_ID
JOIN CFG_BUSINESS_RULES b ON b.BUSINESS_RULE_ID = br.BUSINESS_RULE_ID
WHERE p.PROJECT_ID = :project_id
