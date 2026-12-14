-- Keep the bounded candidate array as an initplan for indexed target lookups.
DELETE FROM AUD_HELD_POSITIONS WHERE HELD_ID = ANY(ARRAY(
    SELECT h.HELD_ID AS held_id
    FROM AUD_HELD_POSITIONS AS h
    WHERE EXISTS (
        SELECT 1
        FROM AUD_PIPELINES_RUN_LOG AS r
        JOIN CFG_PIPELINES AS p ON p.PIPELINE_ID = r.PIPELINE_ID
        WHERE r.PIPELINE_RUN_ID = h.PIPELINE_RUN_ID
          AND p.PROJECT_ID = :project_id
          AND r.STATUS IN ('SUCCESS', 'FAILED', 'SKIPPED', 'CANCELLED')
          AND r.END_DATE < :cutoff
        LIMIT 1
        OFFSET 0
    )
      AND h.CREATED_AT < :cutoff
    ORDER BY h.HELD_ID
    LIMIT 10000
))
