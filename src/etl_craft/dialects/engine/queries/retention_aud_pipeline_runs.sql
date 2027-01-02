DELETE FROM AUD_PIPELINE_RUNS
WHERE
  PIPELINE_RUN_ID IN (
    SELECT
      t.PIPELINE_RUN_ID AS row_id
    FROM AUD_PIPELINE_RUNS AS t
    WHERE
 NOT EXISTS (SELECT 1
 FROM ({{alert_delivery_ledger}}) delivery
 WHERE delivery.PIPELINE_RUN_ID=t.PIPELINE_RUN_ID
 LIMIT 1
 OFFSET 0) AND
      NOT EXISTS (SELECT 1 AS upload_evidence
      FROM AUD_UPLOADS u
      WHERE u.PIPELINE_RUN_ID=t.PIPELINE_RUN_ID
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
            AND r.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
          LIMIT 1
          OFFSET 0
        )
      )
      AND (
        t.TRIGGER_TYPE <> 'SCHEDULE'
        OR EXISTS(
          SELECT
            1
          FROM AUD_PIPELINE_RUNS AS newer
          WHERE
            newer.PIPELINE_ID = t.PIPELINE_ID
            AND newer.TRIGGER_TYPE = 'SCHEDULE'
            AND newer.PIPELINE_RUN_ID > t.PIPELINE_RUN_ID
          LIMIT 1
          OFFSET 0
        )
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_ACTIONS AS incoming
        WHERE
          incoming.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_CONTROL_REQUESTS AS incoming
        WHERE
          incoming.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_CONSUMED_RUNS AS incoming
        WHERE
          incoming.CONSUMED_PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_CONSUMED_RUNS AS incoming
        WHERE
          incoming.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_GATE_DECISIONS AS incoming
        WHERE
          incoming.SELECTED_PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_GATE_DECISIONS AS incoming
        WHERE
          incoming.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM SYS_GATE_WAITS AS incoming
        WHERE
          incoming.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_RUN_INTERVENTIONS AS incoming
        WHERE
          incoming.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_LOAD_RULE_COUNTS AS incoming
        WHERE
          incoming.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
        LIMIT 1
        OFFSET 0
      )
      AND NOT EXISTS(
        SELECT
          1
        FROM AUD_TASK_RUNS AS incoming
        WHERE
          incoming.PIPELINE_RUN_ID = t.PIPELINE_RUN_ID
        LIMIT 1
        OFFSET 0
      )
    ORDER BY
      t.PIPELINE_RUN_ID
    LIMIT 10000
  )
