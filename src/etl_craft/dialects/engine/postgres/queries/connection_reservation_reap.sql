UPDATE AUD_CONNECTION_RESERVATIONS r SET STOPPED_AT=:now
WHERE r.STOPPED_AT IS NULL AND r.EXPIRES_AT<=:now AND NOT EXISTS (
 SELECT 1 AS found FROM pg_stat_activity a
 WHERE a.DATNAME=current_database()
 AND a.APPLICATION_NAME IN (
  'etl-craft-process-' || r.RESERVATION_ID,
  'etl-craft-child-' || r.RESERVATION_ID
 ))
