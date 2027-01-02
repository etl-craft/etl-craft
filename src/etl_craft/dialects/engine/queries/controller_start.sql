INSERT INTO SYS_CONTROLLERS (HOST,
    PROCESS_ID,
    VERSION,
    STARTED_AT,
    HEARTBEAT_AT,
    STARTED_BY,
    STARTED_BY_TYPE,
    ALLOWED_AUTO_RESTARTS)
VALUES (:host, :pid, :version, :now, :now, :actor, :kind, :allowed)
RETURNING CONTROLLER_ID AS controller_id
