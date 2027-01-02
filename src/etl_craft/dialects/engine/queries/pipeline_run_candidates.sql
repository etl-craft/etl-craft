SELECT PIPELINE_RUN_ID AS pipeline_run_id, RUN_KEY AS run_key, RUN_LABEL AS run_label,
       TASK_SELECTION AS task_selection,
           TRIGGER_TYPE AS trigger_kind,
           RUN_DATE AS run_date,
           STATUS AS status
FROM AUD_PIPELINE_RUNS
WHERE PIPELINE_ID = :pipeline_id
ORDER BY PIPELINE_RUN_ID DESC
