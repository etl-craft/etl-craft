-- The state of each of :task_ids under :pipeline_run_id: status, counts, attempts, times and
-- the latest attempt's failure class, as run conditions read them, with the run's full refresh
-- plan and the task code it is read against. A task an operator asked to run again
-- (a RERUN request not yet admitted or resolved) is ``rerun_pending``.
SELECT l.TASK_ID AS task_id, l.STATUS AS status, l.SOURCE_COUNT AS source_count,
       l.ROWS_WRITTEN AS rows_written,
       l.INSERT_COUNT AS insert_count, l.UPDATE_COUNT AS update_count,
       l.DELETE_COUNT AS delete_count, l.REJECT_COUNT AS reject_count,
       l.DUPLICATE_COUNT AS duplicate_count, l.ATTEMPT_COUNT AS attempt_count,
       l.START_DATE AS start_date, l.END_DATE AS end_date,
       (SELECT a.STATUS FROM AUD_TASK_ATTEMPTS a WHERE a.TASK_RUN_ID = l.TASK_RUN_ID
        ORDER BY a.ATTEMPT_ID DESC LIMIT 1) AS attempt_status,
       (SELECT CASE WHEN a.STATUS IN ('FAILED', 'LOST', 'TIMED_OUT')
               THEN a.FAILURE_CLASS ELSE NULL END
        FROM AUD_TASK_ATTEMPTS a WHERE a.TASK_RUN_ID = l.TASK_RUN_ID
        ORDER BY a.ATTEMPT_ID DESC LIMIT 1) AS error_class,
       r.FULL_REFRESH_PLAN AS full_refresh_plan, t.TASK_CODE AS task_code,
       EXISTS (SELECT 1 FROM AUD_RUN_INTERVENTIONS q
               WHERE q.PIPELINE_RUN_ID = l.PIPELINE_RUN_ID AND q.TASK_ID = l.TASK_ID
               AND q.ACTION = 'RERUN' AND q.TO_STATUS IS NULL
               AND NOT EXISTS (SELECT 1 FROM AUD_TASK_ATTEMPTS a
                               WHERE a.TASK_RUN_ID = l.TASK_RUN_ID
                               AND a.QUEUED_AT >= q.REQUESTED_AT)
               AND NOT EXISTS (SELECT 1 FROM AUD_RUN_INTERVENTIONS done
                               WHERE done.PIPELINE_RUN_ID = q.PIPELINE_RUN_ID
                               AND done.TASK_ID = q.TASK_ID AND done.ACTION = 'RERUN'
                               AND done.TO_STATUS IS NOT NULL
                               AND done.INTERVENTION_ID > q.INTERVENTION_ID)) AS rerun_pending
FROM AUD_TASK_RUN_LOG l
JOIN AUD_PIPELINES_RUN_LOG r ON r.PIPELINE_RUN_ID = l.PIPELINE_RUN_ID
JOIN CFG_TASKS t ON t.TASK_ID = l.TASK_ID
WHERE l.PIPELINE_RUN_ID = :pipeline_run_id AND l.TASK_ID IN :task_ids
