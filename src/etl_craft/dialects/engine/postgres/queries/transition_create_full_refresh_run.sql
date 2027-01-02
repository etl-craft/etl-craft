WITH image AS ( {{metadata_capture}} ),
bundle AS (SELECT b.BUNDLE_ID AS bundle_id
FROM AUD_PROJECT_BUNDLES b
WHERE b.PROJECT_ID=(SELECT p.PROJECT_ID
FROM CFG_PIPELINES p
WHERE p.PIPELINE_ID=:pipeline_id) AND b.CONNECTIONS_APPROVED_FLAG='Y'
ORDER BY b.CREATED_AT DESC, b.BUNDLE_ID DESC
LIMIT 1)
INSERT INTO AUD_PIPELINE_RUNS
(PIPELINE_ID,
    STATUS,
    RUN_DATE,
    BACKFILL_FLAG,
    FULL_REFRESH_FLAG,
    FULL_REFRESH_PLAN,
    RUN_KEY,
    TRIGGER_TYPE,
    STARTED_BY,
    STARTED_BY_TYPE,
ENDED_AT, ENDED_BY, ENDED_BY_TYPE, SSO_GROUP_IDS, BUNDLE_ID, METADATA_VERSION, METADATA_SNAPSHOT)
SELECT CAST(:pipeline_id AS bigint) AS pipeline_id,
    CAST(:status AS varchar) AS status,
    :run_date AS run_date,
    :backfill AS backfill,
    :full_refresh AS full_refresh,
    CAST(:full_refresh_plan AS text) AS full_refresh_plan,
:run_key AS run_key,:trigger_kind AS trigger_kind,:actor AS actor,:actor_kind AS actor_kind,
:end_date AS end_date,
    :ended_by AS ended_by,
    :ended_by_kind AS ended_by_kind,
    :sso_group_ids AS sso_group_ids,
CASE
    WHEN :use_reparse THEN CAST(:reparse_bundle AS varchar)
    WHEN :use_bundles THEN (SELECT bundle_id
FROM bundle) ELSE NULL END AS bundle_id,
CASE
    WHEN :use_reparse THEN CAST(:reparse_version AS varchar)
    ELSE encode(sha256(convert_to(CAST(snapshot AS text), 'UTF8')), 'hex') END AS metadata_version,
CASE
    WHEN :use_reparse THEN CAST(:reparse_snapshot AS text)
    ELSE CAST(snapshot AS text) END AS metadata_snapshot
FROM image
WHERE :use_reparse OR NOT :use_bundles OR EXISTS (SELECT 1 AS found
FROM bundle) OR CAST(:status AS varchar)='SKIPPED'
RETURNING PIPELINE_RUN_ID AS pipeline_run_id
