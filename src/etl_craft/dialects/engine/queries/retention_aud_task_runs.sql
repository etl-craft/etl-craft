DELETE FROM AUD_TASK_RUNS
WHERE
  TASK_RUN_ID IN (
    SELECT
      t.TASK_RUN_ID AS row_id
    FROM AUD_TASK_RUNS AS t
    WHERE
      NOT EXISTS (SELECT 1 AS upload_evidence
      FROM AUD_UPLOADS u
      WHERE u.PIPELINE_RUN_ID=t.PIPELINE_RUN_ID
      LIMIT 1
      OFFSET 0) AND
 NOT EXISTS (SELECT 1 AS protected
 FROM SYS_TASK_OFFSETS pending
 WHERE pending.PENDING_TASK_RUN_ID=t.TASK_RUN_ID
 LIMIT 1
 OFFSET 0) AND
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
            AND NOT :runs_to_keep LIKE '%,' || r.PIPELINE_RUN_ID || ',%'
            AND r.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
          LIMIT 1
          OFFSET 0
        )
      )
      AND NOT EXISTS (
        SELECT 1 FROM AUD_ALERT_DELIVERIES delivery
        WHERE delivery.TASK_RUN_ID=t.TASK_RUN_ID
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_BUSINESS_RULE_RUNS AS incoming
        WHERE
          incoming.TASK_RUN_ID = t.TASK_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_CONSUMED_RUNS AS incoming
        WHERE
          incoming.CONSUMED_TASK_RUN_ID = t.TASK_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_GATE_DECISIONS AS incoming
        WHERE
          incoming.SELECTED_TASK_RUN_ID = t.TASK_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_PIPELINE_RUNS AS incoming
        WHERE
          incoming.TRIGGERED_BY_TASK_RUN_ID = t.TASK_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_TASK_ATTEMPTS AS incoming
        WHERE
          incoming.TASK_RUN_ID = t.TASK_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_TASK_EVENTS AS incoming
        WHERE
          incoming.TASK_RUN_ID = t.TASK_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_LOAD_RULE_COUNTS AS incoming
        WHERE
          incoming.TASK_RUN_ID = t.TASK_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_TASK_ITEMS AS incoming
        WHERE
          incoming.TASK_RUN_ID = t.TASK_RUN_ID
        LIMIT 1
        OFFSET 0
      )
    ORDER BY
      t.TASK_RUN_ID
    LIMIT 10000
  )
