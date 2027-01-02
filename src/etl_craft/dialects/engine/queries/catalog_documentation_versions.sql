-- The latest recorded documentation version of every task that has one.
SELECT TASK_ID AS task_id, MAX(VERSION_NUMBER) AS version
FROM AUD_TASK_DOCUMENTATION_VERSIONS
GROUP BY TASK_ID
