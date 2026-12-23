DELETE FROM AUD_SCRATCH_LEFTOVERS
WHERE EVENT_ID = ANY(ARRAY(
    SELECT e.EVENT_ID AS event_id FROM AUD_SCRATCH_LEFTOVERS e
    WHERE e.PROJECT_ID = :project_id AND e.CREATED_AT < :cutoff
      AND (
          e.EVENT_KIND = 'DROPPED'
          OR EXISTS (
              SELECT 1 FROM AUD_SCRATCH_LEFTOVERS d
              WHERE d.PROJECT_ID = e.PROJECT_ID
                AND d.TARGET_KEY = e.TARGET_KEY
                AND d.SCRATCH_OBJECT = e.SCRATCH_OBJECT
                AND d.EVENT_KIND = 'DROPPED'
                AND d.EVENT_ID > e.EVENT_ID
          )
      )
    ORDER BY e.EVENT_ID LIMIT 10000
))
