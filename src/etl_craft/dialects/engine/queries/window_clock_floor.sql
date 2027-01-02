-- Every admitted high is at or before its offset-write clock; source positions may be future-dated.
SELECT MAX(OFFSET_SAVED_AT) AS committed, MAX(PENDING_UPPER_BOUND) AS pending
FROM SYS_TASK_OFFSETS
