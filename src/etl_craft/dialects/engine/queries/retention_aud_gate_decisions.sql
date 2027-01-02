DELETE FROM AUD_GATE_DECISIONS
WHERE
  GATE_DECISION_ID IN (
    SELECT
      t.GATE_DECISION_ID AS row_id
    FROM AUD_GATE_DECISIONS AS t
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
      AND t.DECIDED_AT < :cutoff
    ORDER BY
      t.GATE_DECISION_ID
    LIMIT 10000
  )
