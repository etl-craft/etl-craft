-- The latest :limit runs of every active pipeline, newest first.
SELECT p.PIPELINE_CODE AS pipeline_code, r.PIPELINE_RUN_ID AS pipeline_run_id,
       r.RUN_LABEL AS run_label, r.BUNDLE_ID AS bundle_id, r.METADATA_VERSION AS metadata_version,
       r.STATUS AS status,
       COALESCE((SELECT i.FROM_STATUS FROM AUD_RUN_INTERVENTIONS i
        WHERE i.PIPELINE_RUN_ID=r.PIPELINE_RUN_ID AND i.TASK_ID IS NULL
        AND i.FROM_STATUS IN ('SUCCESS','FAILED','CANCELLED')
        ORDER BY i.INTERVENTION_ID LIMIT 1), r.STATUS) AS first_status,
       CASE WHEN r.BACKFILL_FLAG = 'Y' THEN 'BACKFILL'
            WHEN r.TRIGGER_TYPE = 'SCHEDULE' THEN 'SCHEDULED'
                ELSE 'OTHER' END AS run_kind,
                r.RUN_DATE AS run_date,
                (r.BACKFILL_FLAG = 'Y') AS backfill,
       r.STARTED_AT AS "start",
           r.ENDED_AT AS "end",
           r.SLA_STATUS AS sla_status,
           r.STARTED_BY AS started_by,
       r.STARTED_BY_TYPE AS started_by_kind, r.ENDED_BY AS ended_by,
       r.ENDED_BY_TYPE AS ended_by_kind
FROM (
    SELECT PIPELINE_ID,
        PIPELINE_RUN_ID,
        RUN_LABEL,
        BUNDLE_ID,
        METADATA_VERSION,
        STATUS,
        RUN_DATE,
        BACKFILL_FLAG,
        STARTED_AT,
        ENDED_AT,
           OUTPUT_REVISION,
               REPAIR_PENDING_FLAG,
               TRIGGER_TYPE,
               SLA_STATUS,
               STARTED_BY,
               STARTED_BY_TYPE,
               ENDED_BY,
               ENDED_BY_TYPE,
           ROW_NUMBER() OVER (PARTITION BY PIPELINE_ID ORDER BY PIPELINE_RUN_ID DESC) AS rn
    FROM AUD_PIPELINE_RUNS
    WHERE PIPELINE_ID IN (SELECT PIPELINE_ID FROM CFG_PIPELINES WHERE ACTIVE_FLAG = 'Y')
) r
JOIN CFG_PIPELINES p ON p.PIPELINE_ID = r.PIPELINE_ID
WHERE r.rn <= :limit AND p.ACTIVE_FLAG = 'Y' AND p.PROJECT_ID=:project_id
ORDER BY p.PIPELINE_CODE, r.PIPELINE_RUN_ID DESC
