-- The run-log row of :business_rule_id under :task_run_id, and the keys it flagged when it last
-- ran there. A flag that a later run's rules ended still counts.
SELECT r.BUSINESS_RULE_RUN_ID AS business_rule_run_id, r.STATUS AS status,
       (SELECT COUNT(*) FROM AUD_BUSINESS_RULE_FLAGS x
        WHERE x.BUSINESS_RULE_RUN_ID = r.BUSINESS_RULE_RUN_ID
          AND (x.ACTIVE_FLAG = 'Y' OR x.ENDED_AT > r.ENDED_AT)) AS flagged
FROM AUD_BUSINESS_RULE_RUNS r
WHERE r.BUSINESS_RULE_ID = :business_rule_id AND r.TASK_RUN_ID = :task_run_id
