-- The date :pipeline_run_id runs as of, and whether it is a backfill or a full refresh.
SELECT RUN_DATE AS run_date, BACKFILL_FLAG AS backfill, FULL_REFRESH_FLAG AS full_refresh
FROM AUD_PIPELINE_RUNS
WHERE PIPELINE_RUN_ID = :pipeline_run_id
