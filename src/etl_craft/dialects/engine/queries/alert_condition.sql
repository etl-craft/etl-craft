-- The recorded decision that admitted a condition alert: its condition and the values read.
SELECT d.REASON AS reason
FROM AUD_GATE_DECISIONS d
WHERE d.PIPELINE_RUN_ID=:run_id AND d.TASK_ID=:task_id AND d.CONDITION_TEXT IS NOT NULL
ORDER BY d.GATE_DECISION_ID DESC
LIMIT 1
