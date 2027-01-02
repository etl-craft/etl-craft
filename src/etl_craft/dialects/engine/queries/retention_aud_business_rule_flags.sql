DELETE FROM AUD_BUSINESS_RULE_FLAGS
WHERE
  BUSINESS_RULE_FLAG_ID IN (
    SELECT
      t.BUSINESS_RULE_FLAG_ID AS row_id
    FROM AUD_BUSINESS_RULE_FLAGS AS t
    WHERE
      (
        EXISTS(
          SELECT
            1
          FROM AUD_BUSINESS_RULE_RUNS AS br
          JOIN AUD_TASK_RUNS AS tr
            ON tr.TASK_RUN_ID = br.TASK_RUN_ID
          JOIN AUD_PIPELINE_RUNS AS r
            ON r.PIPELINE_RUN_ID = tr.PIPELINE_RUN_ID
          JOIN CFG_PIPELINES AS p
            ON p.PIPELINE_ID = r.PIPELINE_ID
          WHERE
            br.BUSINESS_RULE_RUN_ID = t.BUSINESS_RULE_RUN_ID
            AND p.PROJECT_ID = :project_id
            AND r.STATUS IN ('SUCCESS', 'FAILED', 'SKIPPED', 'CANCELLED')
            AND r.ENDED_AT < :cutoff
          LIMIT 1
          OFFSET 0
        )
      )
      AND t.ACTIVE_FLAG = 'N'
      AND t.ENDED_AT < :cutoff
    ORDER BY
      t.BUSINESS_RULE_FLAG_ID
    LIMIT 10000
  )
