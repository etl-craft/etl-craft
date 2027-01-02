-- create_table
CREATE TEMPORARY TABLE etl_stage_7_golden_1 AS SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount;

SELECT COUNT(*) FROM etl_stage_7_golden_1;

CREATE ICEBERG TABLE lake.sales.etl_replace_7_golden_2 EXTERNAL_VOLUME = 'SNOWFLAKE_MANAGED' ICEBERG_VERSION = 2 CATALOG = 'SNOWFLAKE' AS SELECT s.*, 30064771072 + CAST(ROW_NUMBER() OVER (ORDER BY NULL) AS BIGINT) AS EC_ROW_ID FROM (SELECT s.*, CAST(42 AS BIGINT) AS EC_PIPELINE_RUN_ID, CAST(1 AS BIGINT) AS EC_PIPELINE_ID, CAST(7 AS BIGINT) AS EC_TASK_RUN_ID FROM etl_stage_7_golden_1 s) s;

ALTER ICEBERG TABLE lake.sales.etl_replace_7_golden_2 RENAME TO lake.sales.orders;

-- create_table_replace
CREATE TEMPORARY TABLE etl_stage_7_golden_1 AS SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount;

SELECT COUNT(*) FROM etl_stage_7_golden_1;

SELECT COALESCE(MAX(EC_ROW_ID), :floor) AS base FROM lake.sales.orders WHERE EC_ROW_ID > :floor AND EC_ROW_ID < :ceiling;

CREATE ICEBERG TABLE lake.sales.etl_replace_7_golden_2 EXTERNAL_VOLUME = 'SNOWFLAKE_MANAGED' ICEBERG_VERSION = 2 CATALOG = 'SNOWFLAKE' AS SELECT s.*, 1 + CAST(ROW_NUMBER() OVER (ORDER BY NULL) AS BIGINT) AS EC_ROW_ID FROM (SELECT s.*, CAST(42 AS BIGINT) AS EC_PIPELINE_RUN_ID, CAST(1 AS BIGINT) AS EC_PIPELINE_ID, CAST(7 AS BIGINT) AS EC_TASK_RUN_ID FROM etl_stage_7_golden_1 s) s;

SELECT GET_DDL('TABLE', :target);

SELECT comment FROM lake.information_schema.tables WHERE lower(table_schema) = lower(:schema) AND lower(table_name) = lower(:table);

ALTER ICEBERG TABLE lake.sales.etl_replace_7_golden_2 SET COMMENT = :comment;

SELECT comment FROM lake.information_schema.tables WHERE lower(table_schema) = lower(:schema) AND lower(table_name) = lower(:table);

ALTER ICEBERG TABLE lake.sales.orders RENAME TO lake.sales.orders__etl_keep_golden;

ALTER ICEBERG TABLE lake.sales.etl_replace_7_golden_2 RENAME TO lake.sales.orders;

DROP TABLE IF EXISTS lake.sales.orders__etl_keep_golden;

-- overwrite_table
CREATE TEMPORARY TABLE etl_stage_7_golden_1 AS SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount;

SELECT COUNT(*) FROM etl_stage_7_golden_1;

SELECT COALESCE(MAX(EC_ROW_ID), :floor) AS base FROM lake.sales.orders WHERE EC_ROW_ID > :floor AND EC_ROW_ID < :ceiling;

CREATE TABLE lake.sales.orders__etl_keep_golden AS SELECT * FROM lake.sales.orders;

TRUNCATE TABLE lake.sales.orders;

INSERT INTO lake.sales.orders (ID, NAME, AMOUNT, EC_PIPELINE_RUN_ID, EC_PIPELINE_ID, EC_TASK_RUN_ID, EC_UPDATED_AT, EC_ROW_ID) SELECT ID, NAME, AMOUNT, :pipeline_run_id, :pipeline_id, :task_run_id, :now, 1 + CAST(ROW_NUMBER() OVER (ORDER BY NULL) AS BIGINT) FROM etl_stage_7_golden_1;

DROP TABLE IF EXISTS lake.sales.orders__etl_keep_golden;

-- append_table
CREATE TEMPORARY TABLE etl_stage_7_golden_1 AS SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount;

SELECT COUNT(*) FROM etl_stage_7_golden_1;

SELECT COALESCE(MAX(EC_ROW_ID), :floor) AS base FROM lake.sales.orders WHERE EC_ROW_ID > :floor AND EC_ROW_ID < :ceiling;

DELETE FROM lake.sales.orders WHERE EC_TASK_RUN_ID = :task_run_id;

INSERT INTO lake.sales.orders (ID, NAME, AMOUNT, EC_PIPELINE_RUN_ID, EC_CREATED_AT, EC_TASK_RUN_ID, EC_PIPELINE_ID, EC_ROW_ID) SELECT ID, NAME, AMOUNT, :pipeline_run_id, :now, :task_run_id, :pipeline_id, 1 + CAST(ROW_NUMBER() OVER (ORDER BY NULL) AS BIGINT) FROM etl_stage_7_golden_1;

-- scd1_merge
SELECT EC_PROTECTION AS protection FROM lake.sales.orders WHERE EC_PROTECTION IS NOT NULL AND EC_PROTECTION NOT LIKE :baseline LIMIT 1;

CREATE TEMPORARY TABLE etl_stage_7_golden_1 AS SELECT etl_src.*, MD5(CASE WHEN etl_src.name IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(etl_src.name AS VARCHAR)) AS VARCHAR) || ':' || CAST(etl_src.name AS VARCHAR) END || CASE WHEN etl_src.amount IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(TO_CHAR(CAST(etl_src.amount AS DECIMAL(10,2)), 'FM99999990.00')) AS VARCHAR) || ':' || TO_CHAR(CAST(etl_src.amount AS DECIMAL(10,2)), 'FM99999990.00') END) AS EC_ROW_HASH FROM (
SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount
) etl_src;

SELECT COALESCE(SUM(n), 0) AS source_rows, COALESCE(SUM(n - 1), 0) AS duplicate_rows, COALESCE(SUM(CASE WHEN k0 IS NULL THEN n ELSE 0 END), 0) AS null_keys, COALESCE(SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END), 0) AS duplicate_keys , (SELECT COUNT(*) FROM etl_stage_7_golden_1 s WHERE NOT EXISTS (SELECT 1 FROM lake.sales.orders t WHERE t.id=s.id)) AS new_keys FROM (SELECT id AS k0, COUNT(*) AS n FROM etl_stage_7_golden_1 GROUP BY id) counted;

CREATE TEMPORARY TABLE etl_scd1_ids_7_golden_2 AS SELECT s.*, NOT EXISTS (SELECT 1 FROM lake.sales.orders t WHERE t.id = s.id) AS __etl_insert_key FROM etl_stage_7_golden_1 s;

SELECT COUNT(*) FROM etl_scd1_ids_7_golden_2 WHERE __etl_insert_key;

SELECT COALESCE(MAX(EC_ROW_ID), :floor) AS base FROM lake.sales.orders WHERE EC_ROW_ID > :floor AND EC_ROW_ID < :ceiling;

MERGE INTO lake.sales.orders t USING (SELECT s.*, CASE WHEN __etl_insert_key THEN 1 + CAST(ROW_NUMBER() OVER (PARTITION BY __etl_insert_key ORDER BY NULL) AS BIGINT) END AS EC_ROW_ID FROM etl_scd1_ids_7_golden_2 s) s ON t.id = s.id WHEN MATCHED AND ((t.EC_ROW_HASH IS DISTINCT FROM s.EC_ROW_HASH OR t.EC_DELETE_FLAG = 'Y')) THEN UPDATE SET NAME = s.NAME, AMOUNT = s.AMOUNT, EC_ROW_HASH = s.EC_ROW_HASH, EC_PIPELINE_RUN_ID = :pipeline_run_id, EC_TASK_RUN_ID = :task_run_id, EC_PIPELINE_ID = :pipeline_id, EC_UPDATED_AT = :now, EC_UPDATED_BY = :updated_by, EC_DELETE_FLAG = 'N', EC_ACTIVE_FLAG = 'Y', EC_PROTECTION = :protection_baseline, EC_ROW_FINGERPRINT = MD5(CASE WHEN s.id IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(s.id AS VARCHAR)) AS VARCHAR) || ':' || CAST(s.id AS VARCHAR) END || CASE WHEN s.name IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(s.name AS VARCHAR)) AS VARCHAR) || ':' || CAST(s.name AS VARCHAR) END || CASE WHEN s.amount IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(TO_CHAR(CAST(s.amount AS DECIMAL(10,2)), 'FM99999990.00')) AS VARCHAR) || ':' || TO_CHAR(CAST(s.amount AS DECIMAL(10,2)), 'FM99999990.00') END || CASE WHEN CAST(:protection_baseline AS VARCHAR) IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(CAST(:protection_baseline AS VARCHAR) AS VARCHAR)) AS VARCHAR) || ':' || CAST(CAST(:protection_baseline AS VARCHAR) AS VARCHAR) END), EC_PROTECTION_REQUEST_ID = NULL WHEN NOT MATCHED THEN INSERT (ID, NAME, AMOUNT, EC_ROW_HASH, EC_PIPELINE_RUN_ID, EC_PIPELINE_ID, EC_TASK_RUN_ID, EC_CREATED_AT, EC_CREATED_BY, EC_UPDATED_AT, EC_UPDATED_BY, EC_DELETE_FLAG, EC_ACTIVE_FLAG, EC_ROW_ID, EC_PROTECTION, EC_ROW_FINGERPRINT, EC_PROTECTION_REQUEST_ID) VALUES (s.ID, s.NAME, s.AMOUNT, s.EC_ROW_HASH, :pipeline_run_id, :pipeline_id, :task_run_id, :now, :updated_by, :now, :updated_by, 'N', 'Y', s.EC_ROW_ID, :protection_baseline, MD5(CASE WHEN s.id IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(s.id AS VARCHAR)) AS VARCHAR) || ':' || CAST(s.id AS VARCHAR) END || CASE WHEN s.name IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(s.name AS VARCHAR)) AS VARCHAR) || ':' || CAST(s.name AS VARCHAR) END || CASE WHEN s.amount IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(TO_CHAR(CAST(s.amount AS DECIMAL(10,2)), 'FM99999990.00')) AS VARCHAR) || ':' || TO_CHAR(CAST(s.amount AS DECIMAL(10,2)), 'FM99999990.00') END || CASE WHEN CAST(:protection_baseline AS VARCHAR) IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(CAST(:protection_baseline AS VARCHAR) AS VARCHAR)) AS VARCHAR) || ':' || CAST(CAST(:protection_baseline AS VARCHAR) AS VARCHAR) END), NULL);

-- scd2_merge
SELECT EC_PROTECTION AS protection FROM lake.sales.orders WHERE EC_PROTECTION IS NOT NULL AND EC_PROTECTION NOT LIKE :baseline LIMIT 1;

CREATE TEMPORARY TABLE etl_stage_7_golden_1 AS SELECT etl_src.*, MD5(CASE WHEN etl_src.name IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(etl_src.name AS VARCHAR)) AS VARCHAR) || ':' || CAST(etl_src.name AS VARCHAR) END || CASE WHEN etl_src.amount IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(TO_CHAR(CAST(etl_src.amount AS DECIMAL(10,2)), 'FM99999990.00')) AS VARCHAR) || ':' || TO_CHAR(CAST(etl_src.amount AS DECIMAL(10,2)), 'FM99999990.00') END) AS EC_ROW_HASH FROM (
SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount
) etl_src;

SELECT COALESCE(SUM(n), 0) AS source_rows, COALESCE(SUM(n - 1), 0) AS duplicate_rows, COALESCE(SUM(CASE WHEN k0 IS NULL THEN n ELSE 0 END), 0) AS null_keys, COALESCE(SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END), 0) AS duplicate_keys  FROM (SELECT id AS k0, COUNT(*) AS n FROM etl_stage_7_golden_1 GROUP BY id) counted;

CREATE TEMPORARY TABLE etl_scd2_ids_7_golden_2 AS SELECT * FROM (SELECT s.*, t.EC_ROW_ID AS __etl_match_row_id, FALSE AS __etl_insert_version FROM etl_stage_7_golden_1 s JOIN lake.sales.orders t ON t.id=s.id AND t.EC_ACTIVE_FLAG='Y' WHERE t.EC_ROW_HASH IS DISTINCT FROM s.EC_ROW_HASH OR t.EC_DELETE_FLAG = 'Y' UNION ALL SELECT s.*, CAST(NULL AS BIGINT) AS __etl_match_row_id, TRUE AS __etl_insert_version FROM etl_stage_7_golden_1 s LEFT JOIN lake.sales.orders t ON t.id=s.id AND t.EC_ACTIVE_FLAG='Y' AND NOT (t.EC_ROW_HASH IS DISTINCT FROM s.EC_ROW_HASH OR t.EC_DELETE_FLAG = 'Y') WHERE t.EC_ROW_ID IS NULL) changes;

SELECT COALESCE(SUM(CASE WHEN __etl_insert_version THEN 0 ELSE 1 END),0) AS closed, COALESCE(SUM(CASE WHEN __etl_insert_version THEN 1 ELSE 0 END),0) AS inserted FROM etl_scd2_ids_7_golden_2 changes;

SELECT COALESCE(MAX(EC_ROW_ID), :floor) AS base FROM lake.sales.orders WHERE EC_ROW_ID > :floor AND EC_ROW_ID < :ceiling;

MERGE INTO lake.sales.orders t USING (SELECT numbered.*, CASE WHEN __etl_insert_version THEN 1 + CAST(ROW_NUMBER() OVER (PARTITION BY __etl_insert_version ORDER BY NULL) AS BIGINT) ELSE __etl_match_row_id END AS __etl_new_row_id FROM etl_scd2_ids_7_golden_2 numbered) s ON t.EC_ROW_ID=s.__etl_match_row_id WHEN MATCHED THEN UPDATE SET EC_ACTIVE_FLAG='N', EC_UPDATED_AT=:now, EC_UPDATED_BY=:updated_by, EC_PIPELINE_RUN_ID=:pipeline_run_id, EC_TASK_RUN_ID=:task_run_id, EC_PIPELINE_ID=:pipeline_id, EC_PROTECTION_REQUEST_ID=:protection_request_id WHEN NOT MATCHED AND s.__etl_insert_version THEN INSERT (ID, NAME, AMOUNT, EC_ROW_HASH, EC_PIPELINE_RUN_ID, EC_PIPELINE_ID, EC_TASK_RUN_ID, EC_CREATED_AT, EC_CREATED_BY, EC_UPDATED_AT, EC_UPDATED_BY, EC_DELETE_FLAG, EC_ACTIVE_FLAG, EC_ROW_ID, EC_PROTECTION, EC_ROW_FINGERPRINT, EC_PROTECTION_REQUEST_ID) VALUES (s.ID, s.NAME, s.AMOUNT, s.EC_ROW_HASH, :pipeline_run_id, :pipeline_id, :task_run_id, :now, :updated_by, :now, :updated_by, 'N', 'Y', s.__etl_new_row_id, :protection_baseline, MD5(CASE WHEN s.id IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(s.id AS VARCHAR)) AS VARCHAR) || ':' || CAST(s.id AS VARCHAR) END || CASE WHEN s.name IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(s.name AS VARCHAR)) AS VARCHAR) || ':' || CAST(s.name AS VARCHAR) END || CASE WHEN s.amount IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(TO_CHAR(CAST(s.amount AS DECIMAL(10,2)), 'FM99999990.00')) AS VARCHAR) || ':' || TO_CHAR(CAST(s.amount AS DECIMAL(10,2)), 'FM99999990.00') END || CASE WHEN CAST(:protection_baseline AS VARCHAR) IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(CAST(:protection_baseline AS VARCHAR) AS VARCHAR)) AS VARCHAR) || ':' || CAST(CAST(:protection_baseline AS VARCHAR) AS VARCHAR) END), NULL);

-- delete_rows
SELECT EC_PROTECTION AS protection FROM lake.sales.orders WHERE EC_PROTECTION IS NOT NULL AND EC_PROTECTION NOT LIKE :baseline LIMIT 1;

CREATE TEMPORARY TABLE etl_stage_7_golden_1 AS SELECT 1 AS id;

SELECT COALESCE(SUM(n), 0) AS source_rows, COALESCE(SUM(n - 1), 0) AS duplicate_rows, COALESCE(SUM(CASE WHEN k0 IS NULL THEN n ELSE 0 END), 0) AS null_keys, COALESCE(SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END), 0) AS duplicate_keys  FROM (SELECT id AS k0, COUNT(*) AS n FROM etl_stage_7_golden_1 GROUP BY id) counted;

MERGE INTO lake.sales.orders t USING (SELECT id FROM etl_stage_7_golden_1 GROUP BY id) s ON t.id=s.id WHEN MATCHED AND (t.EC_ACTIVE_FLAG='Y' AND t.EC_DELETE_FLAG='N') THEN UPDATE SET EC_DELETE_FLAG='Y', EC_ACTIVE_FLAG='N', EC_UPDATED_AT=:now, EC_PIPELINE_RUN_ID=:pipeline_run_id, EC_PIPELINE_ID=:pipeline_id, EC_TASK_RUN_ID=:task_run_id, EC_UPDATED_BY=:updated_by;

-- delete_rows_hard
SELECT EC_PROTECTION AS protection FROM lake.sales.orders WHERE EC_PROTECTION IS NOT NULL AND EC_PROTECTION NOT LIKE :baseline LIMIT 1;

CREATE TEMPORARY TABLE etl_stage_7_golden_1 AS SELECT 1 AS id;

SELECT COALESCE(SUM(n), 0) AS source_rows, COALESCE(SUM(n - 1), 0) AS duplicate_rows, COALESCE(SUM(CASE WHEN k0 IS NULL THEN n ELSE 0 END), 0) AS null_keys, COALESCE(SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END), 0) AS duplicate_keys  FROM (SELECT id AS k0, COUNT(*) AS n FROM etl_stage_7_golden_1 GROUP BY id) counted;

SELECT DISTINCT MD5(CASE WHEN t.id IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(t.id AS VARCHAR)) AS VARCHAR) || ':' || CAST(t.id AS VARCHAR) END) AS key_hash FROM lake.sales.orders t WHERE EXISTS (SELECT 1 FROM etl_stage_7_golden_1 s WHERE t.id=s.id) AND t.EC_PROTECTION IS NOT NULL;

MERGE INTO lake.sales.orders t USING (SELECT DISTINCT id FROM etl_stage_7_golden_1) s ON t.id=s.id WHEN MATCHED THEN DELETE;

-- drop_table
DROP TABLE lake.sales.orders;

-- create_view
CREATE OR REPLACE VIEW lake.sales.orders COPY GRANTS AS SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount;

-- setup_table
CREATE ICEBERG TABLE lake.sales.orders (id BIGINT NOT NULL, name VARCHAR, amount DECIMAL(10,2), EC_PIPELINE_RUN_ID BIGINT, EC_PIPELINE_ID BIGINT, EC_TASK_RUN_ID BIGINT, EC_ROW_HASH VARCHAR, EC_CREATED_AT TIMESTAMP_NTZ(6), EC_CREATED_BY VARCHAR, EC_UPDATED_AT TIMESTAMP_NTZ(6), EC_UPDATED_BY VARCHAR, EC_DELETE_FLAG VARCHAR, EC_ACTIVE_FLAG VARCHAR, EC_PROTECTION VARCHAR, EC_ROW_FINGERPRINT VARCHAR, EC_PROTECTION_REQUEST_ID VARCHAR, EC_ROW_ID BIGINT) EXTERNAL_VOLUME = 'SNOWFLAKE_MANAGED' ICEBERG_VERSION = 2 CATALOG = 'SNOWFLAKE';
