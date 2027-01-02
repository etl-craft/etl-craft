WITH live_attempt AS materialized (
    SELECT a.ATTEMPT_ID, a.LEASE_EXPIRES_AT FROM AUD_TASK_ATTEMPTS a
    WHERE a.ATTEMPT_ID=:attempt_id AND a.LEASE_OWNER_ID=CAST(:owner AS varchar)
      AND a.STATUS IN ('CLAIMED','RUNNING') AND a.LEASE_EXPIRES_AT>clock_timestamp()
    FOR UPDATE
), requested AS (SELECT lock_key, resource_name, confirmed
FROM jsonb_to_recordset(CAST(:resources AS jsonb)) AS resources(lock_key bigint,
    resource_name varchar,
    confirmed varchar))
INSERT INTO SYS_RESOURCE_LOCKS
(LOCK_KEY,
    RESOURCE_NAME,
    HOLDER_ID,
    ATTEMPT_ID,
    LEASE_OWNER_ID,
    ACQUIRED_BY,
    ACQUIRED_BY_TYPE,
    ACQUIRED_AT,
    LEASE_EXPIRES_AT)
SELECT requested.lock_key,
    requested.resource_name,
    :holder,
    :attempt_id,
    CAST(:owner AS varchar),
    :actor,
    :kind,
    clock_timestamp(),
    CASE
    WHEN CAST(:attempt_id AS bigint) IS NULL THEN clock_timestamp() +
        make_interval(secs => :seconds)
 ELSE (SELECT LEAST(a.LEASE_EXPIRES_AT, clock_timestamp() + make_interval(secs => :seconds))
       FROM live_attempt a) END
FROM requested
WHERE CAST(:attempt_id AS bigint) IS NULL OR EXISTS (SELECT 1 FROM live_attempt)

ORDER BY requested.lock_key
ON CONFLICT (LOCK_KEY) DO UPDATE SET
    RESOURCE_NAME = excluded.RESOURCE_NAME, HOLDER_ID = excluded.HOLDER_ID,
    ATTEMPT_ID = excluded.ATTEMPT_ID, LEASE_OWNER_ID = excluded.LEASE_OWNER_ID,
    ACQUIRED_BY = excluded.ACQUIRED_BY, ACQUIRED_BY_TYPE = excluded.ACQUIRED_BY_TYPE,
    ACQUIRED_AT = excluded.ACQUIRED_AT, LEASE_EXPIRES_AT = excluded.LEASE_EXPIRES_AT
WHERE (SYS_RESOURCE_LOCKS.HOLDER_ID = :holder
    AND SYS_RESOURCE_LOCKS.ATTEMPT_ID = CAST(:attempt_id AS bigint))
   OR (SYS_RESOURCE_LOCKS.HOLDER_ID = (SELECT confirmed
FROM requested
WHERE requested.lock_key=SYS_RESOURCE_LOCKS.LOCK_KEY)
  AND (SYS_RESOURCE_LOCKS.LEASE_EXPIRES_AT <= clock_timestamp()
   OR (SYS_RESOURCE_LOCKS.ATTEMPT_ID IS NOT NULL AND NOT EXISTS (SELECT 1 FROM AUD_TASK_ATTEMPTS a
        WHERE a.ATTEMPT_ID = SYS_RESOURCE_LOCKS.ATTEMPT_ID
        AND a.LEASE_OWNER_ID = SYS_RESOURCE_LOCKS.LEASE_OWNER_ID
        AND a.STATUS IN ('CLAIMED','RUNNING') AND a.LEASE_EXPIRES_AT > clock_timestamp()))))
RETURNING LOCK_KEY AS lock_key, LEASE_EXPIRES_AT AS lease_expires_at, clock_timestamp() AS db_now
