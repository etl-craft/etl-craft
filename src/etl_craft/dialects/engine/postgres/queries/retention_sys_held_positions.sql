-- Keep the bounded candidate array as an initplan for indexed target lookups.
DELETE FROM SYS_HELD_POSITIONS WHERE HELD_POSITION_ID = ANY(ARRAY(
    SELECT h.HELD_POSITION_ID AS held_id
    FROM SYS_HELD_POSITIONS AS h
    WHERE EXISTS (
        SELECT 1
        FROM AUD_PIPELINE_RUNS AS r
        JOIN CFG_PIPELINES AS p ON p.PIPELINE_ID = r.PIPELINE_ID
        WHERE r.PIPELINE_RUN_ID = h.PIPELINE_RUN_ID
          AND p.PROJECT_ID = :project_id
          AND r.STATUS IN ('SUCCESS', 'FAILED', 'SKIPPED', 'CANCELLED')
          AND r.ENDED_AT < :cutoff
        LIMIT 1
        OFFSET 0
    )
      AND h.CREATED_AT < :cutoff
    ORDER BY h.HELD_POSITION_ID
    LIMIT 10000
))
