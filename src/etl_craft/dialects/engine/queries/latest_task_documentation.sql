-- The latest recorded version of :task_id's documentation.
SELECT VERSION_NUMBER AS version, DOCUMENTATION_HASH AS documentation_hash
FROM AUD_TASK_DOCUMENTATION_VERSIONS
WHERE TASK_ID = :task_id
ORDER BY VERSION_NUMBER DESC
LIMIT 1
