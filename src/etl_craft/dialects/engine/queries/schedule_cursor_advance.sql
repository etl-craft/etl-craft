-- The controller handled a tick without starting a run (missed, or its run was still active).
INSERT INTO SYS_SCHEDULE_CURSORS (PIPELINE_ID, LAST_TICK_KEY, ROW_CHANGED_AT)
VALUES (:pipeline_id, :tick_key, :now)
ON CONFLICT (PIPELINE_ID) DO UPDATE SET LAST_TICK_KEY = excluded.LAST_TICK_KEY,
    ROW_CHANGED_AT = excluded.ROW_CHANGED_AT
WHERE excluded.LAST_TICK_KEY > SYS_SCHEDULE_CURSORS.LAST_TICK_KEY
