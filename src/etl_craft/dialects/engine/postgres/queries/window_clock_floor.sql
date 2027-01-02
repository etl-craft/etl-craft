-- Preserve the driver's typed UTC instants for clock rollback checks.
SELECT MAX(OFFSET_SAVED_AT) AS committed, MAX(PENDING_UPPER_BOUND) AS pending
FROM SYS_TASK_OFFSETS
