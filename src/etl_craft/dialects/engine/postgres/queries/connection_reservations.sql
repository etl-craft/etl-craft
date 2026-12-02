-- Reservations that still hold budget. A running reservation counts in full while its lease is
-- unexpired or a session carries its process or child tag. Once its process stopped it, only its
-- task children's allowance counts, and only while a child session lives: a transaction pooler
-- keeps the process tag on shared server sessions after the process has gone.
SELECT r.RESERVATION_ID AS reservation_id,r.ROLE AS role,r.HOST AS host,r.PID AS pid,
CASE WHEN r.STOPPED_AT IS NULL THEN r.POOL_CONNECTIONS ELSE 0 END AS pool_connections,
CASE WHEN r.STOPPED_AT IS NULL THEN r.SESSION_CONNECTIONS ELSE 0 END AS session_connections,
r.LOCAL_TASK_CONNECTIONS AS local_task_connections,
    r.HEARTBEAT_AT AS heartbeat_at,
    r.EXPIRES_AT AS expires_at
FROM AUD_CONNECTION_RESERVATIONS r
WHERE r.RESERVATION_ID IN (
 SELECT future.RESERVATION_ID AS reservation_id FROM AUD_CONNECTION_RESERVATIONS future
 WHERE future.STOPPED_AT IS NULL AND future.EXPIRES_AT>:now
 UNION
 SELECT substring(a.APPLICATION_NAME,19) AS reservation_id FROM pg_stat_activity a
 WHERE a.DATNAME=current_database() AND a.APPLICATION_NAME LIKE 'etl-craft-process-%'
 UNION
 SELECT substring(a.APPLICATION_NAME,17) AS reservation_id FROM pg_stat_activity a
 WHERE a.DATNAME=current_database() AND a.APPLICATION_NAME LIKE 'etl-craft-child-%'
)
AND (r.STOPPED_AT IS NULL OR r.RESERVATION_ID IN (
 SELECT substring(a.APPLICATION_NAME,17) AS reservation_id FROM pg_stat_activity a
 WHERE a.DATNAME=current_database() AND a.APPLICATION_NAME LIKE 'etl-craft-child-%'
))
ORDER BY r.RESERVATION_ID
