-- The controller handled a tick without starting a run (its run was still active): remember it.
INSERT INTO AUD_SCHEDULE_CURSORS (PIPELINE_ID, LAST_TICK_KEY, UPDATED_AT)
VALUES (:pipeline_id, :tick_key, :now)
ON CONFLICT (PIPELINE_ID) DO UPDATE SET LAST_TICK_KEY = excluded.LAST_TICK_KEY,
    UPDATED_AT = excluded.UPDATED_AT
WHERE excluded.LAST_TICK_KEY > AUD_SCHEDULE_CURSORS.LAST_TICK_KEY
