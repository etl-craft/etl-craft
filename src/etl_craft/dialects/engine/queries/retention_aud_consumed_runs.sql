DELETE FROM AUD_CONSUMED_RUNS
WHERE
  CONSUMED_RUN_ID IN (
    SELECT
      t.CONSUMED_RUN_ID AS row_id
    FROM AUD_CONSUMED_RUNS AS t
    WHERE
      (
        EXISTS(
          SELECT
            1
          FROM AUD_PIPELINE_RUNS AS r
          JOIN CFG_PIPELINES AS p
            ON p.PIPELINE_ID = r.PIPELINE_ID
          WHERE
            p.PROJECT_ID = :project_id
            AND r.STATUS IN ('SUCCESS', 'FAILED', 'SKIPPED', 'CANCELLED')
            AND r.ENDED_AT < :cutoff
            AND r.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
          LIMIT 1
          OFFSET 0
        )
      )
      AND t.CONSUMED_AT < :cutoff
    ORDER BY
      t.CONSUMED_RUN_ID
    LIMIT 10000
  )
