-- Monitor: scheduled runs whose tick is at or after the earliest tick checked. Keys are
-- schedule:<UTC ISO instant>; the C collation keeps byte order, which is time order.
SELECT r.PIPELINE_ID AS pipeline_id, r.RUN_KEY AS run_key
FROM AUD_PIPELINES_RUN_LOG r
WHERE r.TRIGGER_KIND='SCHEDULE'
    AND (r.RUN_KEY COLLATE "C") >= CAST(:first_key AS varchar) COLLATE "C"
