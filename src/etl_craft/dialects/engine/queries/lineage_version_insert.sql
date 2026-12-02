-- Publish a table's next lineage version; its number follows the latest one, read through the
-- unique version index.
INSERT INTO AUD_LINEAGE_VERSIONS (PROJECT_ID,
    TARGET_CATALOG_NAME,
    TARGET_SCHEMA_NAME,
    TARGET_TABLE_NAME,
    VERSION_NUMBER,
    EDGES_HASH,
    VALID_FROM,
    VALID_TO,
    CURRENT_FLAG)
SELECT :project_id AS project_id,CAST(:catalog_name AS varchar) AS catalog_name,
CAST(:schema_name AS varchar) AS schema_name,CAST(:table_name AS varchar) AS table_name,
COALESCE((SELECT MAX(v.VERSION_NUMBER) AS version_number FROM AUD_LINEAGE_VERSIONS v
WHERE v.PROJECT_ID=:project_id AND COALESCE(v.TARGET_CATALOG_NAME,
    '')=COALESCE(CAST(:catalog_name AS varchar),
    '')
AND v.TARGET_SCHEMA_NAME=CAST(:schema_name AS varchar)
    AND v.TARGET_TABLE_NAME=CAST(:table_name AS varchar)),
    0)+1 AS version_number,
:edges_hash AS edges_hash,:now AS valid_from,:forever AS valid_to,'Y' AS current_flag
