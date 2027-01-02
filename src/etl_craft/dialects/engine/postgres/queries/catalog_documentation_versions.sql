-- The latest recorded documentation version of every task that has one.
SELECT t.TASK_ID AS task_id, latest.VERSION_NUMBER AS version
FROM CFG_TASKS t
CROSS JOIN LATERAL (
    SELECT VERSION_NUMBER FROM AUD_TASK_DOCUMENTATION_VERSIONS d
    WHERE d.TASK_ID=t.TASK_ID ORDER BY VERSION_NUMBER DESC LIMIT 1
) latest
