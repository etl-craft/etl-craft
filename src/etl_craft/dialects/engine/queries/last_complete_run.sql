-- The newest whole-pipeline run before :run_id that ended SUCCESS with all of :task_ids. A task
-- that did not run, because a standing pause supplied its SUCCESS, does not count.
SELECT r.PIPELINE_RUN_ID AS run_id
FROM AUD_PIPELINES_RUN_LOG r
WHERE r.PIPELINE_ID = :pipeline_id
  AND r.PIPELINE_RUN_ID < :run_id
  AND r.STATUS = 'SUCCESS'
  AND r.TASK_SELECTION IS NULL
  AND (SELECT COUNT(*) FROM AUD_TASK_RUN_LOG t
       WHERE t.TASK_ID IN :task_ids
         AND t.PIPELINE_RUN_ID = r.PIPELINE_RUN_ID
         AND t.STATUS = 'SUCCESS'
         AND (NOT EXISTS (SELECT 1 FROM AUD_RUN_INTERVENTIONS i
                          WHERE i.PIPELINE_RUN_ID = r.PIPELINE_RUN_ID
                            AND i.TASK_ID = t.TASK_ID
                            AND i.ACTION = 'PAUSE_APPLIED'
                            AND i.TO_STATUS = 'SUCCESS')
              OR EXISTS (SELECT 1 FROM AUD_TASK_ATTEMPTS a
                         WHERE a.TASK_RUN_ID = t.TASK_RUN_ID AND a.STATUS = 'SUCCESS'))) = :tasks
ORDER BY r.PIPELINE_RUN_ID DESC
LIMIT 1
