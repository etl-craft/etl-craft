-- create_table
CREATE TABLE lake.sales.etl_stage_7_golden_1 AS SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount;

SELECT COUNT(*) FROM lake.sales.etl_stage_7_golden_1;

CREATE OR REPLACE TABLE lake.sales.orders AS SELECT s.*, 30064771072 + CAST(ROW_NUMBER() OVER (ORDER BY NULL) AS BIGINT) AS EC_ROW_ID FROM (SELECT s.*, CAST(42 AS BIGINT) AS EC_PIPELINE_RUN_ID, CAST(1 AS BIGINT) AS EC_PIPELINE_ID, CAST(7 AS BIGINT) AS EC_TASK_RUN_ID FROM lake.sales.etl_stage_7_golden_1 s) s;

DROP TABLE IF EXISTS lake.sales.etl_stage_7_golden_1;

-- create_table_replace
CREATE TABLE lake.sales.etl_stage_7_golden_1 AS SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount;

SELECT COUNT(*) FROM lake.sales.etl_stage_7_golden_1;

SELECT COALESCE(MAX(EC_ROW_ID), :floor) AS base FROM lake.sales.orders WHERE EC_ROW_ID > :floor AND EC_ROW_ID < :ceiling;

SHOW CREATE TABLE lake.sales.orders;

CREATE OR REPLACE TABLE lake.sales.orders AS SELECT s.*, 1 + CAST(ROW_NUMBER() OVER (ORDER BY NULL) AS BIGINT) AS EC_ROW_ID FROM (SELECT s.*, CAST(42 AS BIGINT) AS EC_PIPELINE_RUN_ID, CAST(1 AS BIGINT) AS EC_PIPELINE_ID, CAST(7 AS BIGINT) AS EC_TASK_RUN_ID FROM lake.sales.etl_stage_7_golden_1 AS s) AS s;

DROP TABLE IF EXISTS lake.sales.etl_stage_7_golden_1;

-- overwrite_table
CREATE TABLE lake.sales.etl_stage_7_golden_1 AS SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount;

SELECT COUNT(*) FROM lake.sales.etl_stage_7_golden_1;

SELECT COALESCE(MAX(EC_ROW_ID), :floor) AS base FROM lake.sales.orders WHERE EC_ROW_ID > :floor AND EC_ROW_ID < :ceiling;

SHOW CREATE TABLE lake.sales.orders;

CREATE OR REPLACE TABLE lake.sales.orders AS SELECT CAST(id AS BIGINT) AS id, CAST(name AS VARCHAR) AS name, CAST(amount AS DECIMAL) AS amount, CAST(:pipeline_run_id AS BIGINT) AS EC_PIPELINE_RUN_ID, CAST(:pipeline_id AS BIGINT) AS EC_PIPELINE_ID, CAST(:task_run_id AS BIGINT) AS EC_TASK_RUN_ID, CAST(:now AS TIMESTAMP(6) WITH TIME ZONE) AS EC_UPDATED_AT, 1 + CAST(ROW_NUMBER() OVER (ORDER BY NULL) AS BIGINT) AS EC_ROW_ID FROM lake.sales.etl_stage_7_golden_1;

DROP TABLE IF EXISTS lake.sales.etl_stage_7_golden_1;

-- append_table
CREATE TABLE lake.sales.etl_stage_7_golden_1 AS SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount;

SELECT COUNT(*) FROM lake.sales.etl_stage_7_golden_1;

SELECT COALESCE(MAX(EC_ROW_ID), :floor) AS base FROM lake.sales.orders WHERE EC_ROW_ID > :floor AND EC_ROW_ID < :ceiling;

DELETE FROM lake.sales.orders WHERE EC_TASK_RUN_ID = :task_run_id;

INSERT INTO lake.sales.orders (id, name, amount, EC_PIPELINE_RUN_ID, EC_CREATED_AT, EC_TASK_RUN_ID, EC_PIPELINE_ID, EC_ROW_ID) SELECT id, name, amount, :pipeline_run_id, :now, :task_run_id, :pipeline_id, 1 + CAST(ROW_NUMBER() OVER (ORDER BY NULL) AS BIGINT) FROM lake.sales.etl_stage_7_golden_1;

DROP TABLE IF EXISTS lake.sales.etl_stage_7_golden_1;

-- scd1_merge
SELECT EC_PROTECTION AS protection FROM lake.sales.orders WHERE EC_PROTECTION IS NOT NULL AND EC_PROTECTION NOT LIKE :baseline LIMIT 1;

CREATE TABLE lake.sales.etl_stage_7_golden_1 AS SELECT etl_src.*, lower(to_hex(md5(to_utf8(CASE WHEN etl_src.name IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(etl_src.name AS VARCHAR)) AS VARCHAR) || ':' || CAST(etl_src.name AS VARCHAR) END || CASE WHEN etl_src.amount IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(CAST(etl_src.amount AS DECIMAL(10,2)) AS VARCHAR)) AS VARCHAR) || ':' || CAST(CAST(etl_src.amount AS DECIMAL(10,2)) AS VARCHAR) END)))) AS EC_ROW_HASH FROM (
SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount
) etl_src;

SELECT COALESCE(SUM(n), 0) AS source_rows, COALESCE(SUM(n - 1), 0) AS duplicate_rows, COALESCE(SUM(CASE WHEN k0 IS NULL THEN n ELSE 0 END), 0) AS null_keys, COALESCE(SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END), 0) AS duplicate_keys , (SELECT COUNT(*) FROM lake.sales.etl_stage_7_golden_1 s WHERE NOT EXISTS (SELECT 1 FROM lake.sales.orders t WHERE t.id=s.id)) AS new_keys FROM (SELECT id AS k0, COUNT(*) AS n FROM lake.sales.etl_stage_7_golden_1 GROUP BY id) counted;

CREATE TABLE lake.sales.etl_scd1_ids_7_golden_2 AS SELECT s.*, NOT EXISTS (SELECT 1 FROM lake.sales.orders t WHERE t.id = s.id) AS __etl_insert_key FROM lake.sales.etl_stage_7_golden_1 s;

SELECT COUNT(*) FROM lake.sales.etl_scd1_ids_7_golden_2 WHERE __etl_insert_key;

SELECT COALESCE(MAX(EC_ROW_ID), :floor) AS base FROM lake.sales.orders WHERE EC_ROW_ID > :floor AND EC_ROW_ID < :ceiling;

MERGE INTO lake.sales.orders t USING (SELECT s.*, CASE WHEN __etl_insert_key THEN 1 + CAST(ROW_NUMBER() OVER (PARTITION BY __etl_insert_key ORDER BY NULL) AS BIGINT) END AS EC_ROW_ID FROM lake.sales.etl_scd1_ids_7_golden_2 s) s ON t.id = s.id WHEN MATCHED AND ((t.EC_ROW_HASH IS DISTINCT FROM s.EC_ROW_HASH OR t.EC_DELETE_FLAG = 'Y')) THEN UPDATE SET name = s.name, amount = s.amount, EC_ROW_HASH = s.EC_ROW_HASH, EC_PIPELINE_RUN_ID = :pipeline_run_id, EC_TASK_RUN_ID = :task_run_id, EC_PIPELINE_ID = :pipeline_id, EC_UPDATED_AT = :now, EC_UPDATED_BY = :updated_by, EC_DELETE_FLAG = 'N', EC_ACTIVE_FLAG = 'Y', EC_PROTECTION = :protection_baseline, EC_ROW_FINGERPRINT = lower(to_hex(md5(to_utf8(CASE WHEN s.id IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(s.id AS VARCHAR)) AS VARCHAR) || ':' || CAST(s.id AS VARCHAR) END || CASE WHEN s.name IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(s.name AS VARCHAR)) AS VARCHAR) || ':' || CAST(s.name AS VARCHAR) END || CASE WHEN s.amount IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(CAST(s.amount AS DECIMAL(10,2)) AS VARCHAR)) AS VARCHAR) || ':' || CAST(CAST(s.amount AS DECIMAL(10,2)) AS VARCHAR) END || CASE WHEN CAST(:protection_baseline AS VARCHAR) IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(CAST(:protection_baseline AS VARCHAR) AS VARCHAR)) AS VARCHAR) || ':' || CAST(CAST(:protection_baseline AS VARCHAR) AS VARCHAR) END)))), EC_PROTECTION_REQUEST_ID = NULL WHEN NOT MATCHED THEN INSERT (id, name, amount, EC_ROW_HASH, EC_PIPELINE_RUN_ID, EC_PIPELINE_ID, EC_TASK_RUN_ID, EC_CREATED_AT, EC_CREATED_BY, EC_UPDATED_AT, EC_UPDATED_BY, EC_DELETE_FLAG, EC_ACTIVE_FLAG, EC_ROW_ID, EC_PROTECTION, EC_ROW_FINGERPRINT, EC_PROTECTION_REQUEST_ID) VALUES (s.id, s.name, s.amount, s.EC_ROW_HASH, :pipeline_run_id, :pipeline_id, :task_run_id, :now, :updated_by, :now, :updated_by, 'N', 'Y', s.EC_ROW_ID, :protection_baseline, lower(to_hex(md5(to_utf8(CASE WHEN s.id IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(s.id AS VARCHAR)) AS VARCHAR) || ':' || CAST(s.id AS VARCHAR) END || CASE WHEN s.name IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(s.name AS VARCHAR)) AS VARCHAR) || ':' || CAST(s.name AS VARCHAR) END || CASE WHEN s.amount IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(CAST(s.amount AS DECIMAL(10,2)) AS VARCHAR)) AS VARCHAR) || ':' || CAST(CAST(s.amount AS DECIMAL(10,2)) AS VARCHAR) END || CASE WHEN CAST(:protection_baseline AS VARCHAR) IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(CAST(:protection_baseline AS VARCHAR) AS VARCHAR)) AS VARCHAR) || ':' || CAST(CAST(:protection_baseline AS VARCHAR) AS VARCHAR) END)))), NULL);

DROP TABLE IF EXISTS lake.sales.etl_stage_7_golden_1;

DROP TABLE IF EXISTS lake.sales.etl_scd1_ids_7_golden_2;

-- scd2_merge
SELECT EC_PROTECTION AS protection FROM lake.sales.orders WHERE EC_PROTECTION IS NOT NULL AND EC_PROTECTION NOT LIKE :baseline LIMIT 1;

CREATE TABLE lake.sales.etl_stage_7_golden_1 AS SELECT etl_src.*, lower(to_hex(md5(to_utf8(CASE WHEN etl_src.name IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(etl_src.name AS VARCHAR)) AS VARCHAR) || ':' || CAST(etl_src.name AS VARCHAR) END || CASE WHEN etl_src.amount IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(CAST(etl_src.amount AS DECIMAL(10,2)) AS VARCHAR)) AS VARCHAR) || ':' || CAST(CAST(etl_src.amount AS DECIMAL(10,2)) AS VARCHAR) END)))) AS EC_ROW_HASH FROM (
SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount
) etl_src;

SELECT COALESCE(SUM(n), 0) AS source_rows, COALESCE(SUM(n - 1), 0) AS duplicate_rows, COALESCE(SUM(CASE WHEN k0 IS NULL THEN n ELSE 0 END), 0) AS null_keys, COALESCE(SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END), 0) AS duplicate_keys  FROM (SELECT id AS k0, COUNT(*) AS n FROM lake.sales.etl_stage_7_golden_1 GROUP BY id) counted;

CREATE TABLE lake.sales.etl_scd2_ids_7_golden_2 AS SELECT * FROM (SELECT s.*, t.EC_ROW_ID AS __etl_match_row_id, FALSE AS __etl_insert_version FROM lake.sales.etl_stage_7_golden_1 s JOIN lake.sales.orders t ON t.id=s.id AND t.EC_ACTIVE_FLAG='Y' WHERE t.EC_ROW_HASH IS DISTINCT FROM s.EC_ROW_HASH OR t.EC_DELETE_FLAG = 'Y' UNION ALL SELECT s.*, CAST(NULL AS BIGINT) AS __etl_match_row_id, TRUE AS __etl_insert_version FROM lake.sales.etl_stage_7_golden_1 s LEFT JOIN lake.sales.orders t ON t.id=s.id AND t.EC_ACTIVE_FLAG='Y' AND NOT (t.EC_ROW_HASH IS DISTINCT FROM s.EC_ROW_HASH OR t.EC_DELETE_FLAG = 'Y') WHERE t.EC_ROW_ID IS NULL) changes;

SELECT COALESCE(SUM(CASE WHEN __etl_insert_version THEN 0 ELSE 1 END),0) AS closed, COALESCE(SUM(CASE WHEN __etl_insert_version THEN 1 ELSE 0 END),0) AS inserted FROM lake.sales.etl_scd2_ids_7_golden_2 changes;

SELECT COALESCE(MAX(EC_ROW_ID), :floor) AS base FROM lake.sales.orders WHERE EC_ROW_ID > :floor AND EC_ROW_ID < :ceiling;

MERGE INTO lake.sales.orders t USING (SELECT numbered.*, CASE WHEN __etl_insert_version THEN 1 + CAST(ROW_NUMBER() OVER (PARTITION BY __etl_insert_version ORDER BY NULL) AS BIGINT) ELSE __etl_match_row_id END AS __etl_new_row_id FROM lake.sales.etl_scd2_ids_7_golden_2 numbered) s ON t.EC_ROW_ID=s.__etl_match_row_id WHEN MATCHED THEN UPDATE SET EC_ACTIVE_FLAG='N', EC_UPDATED_AT=:now, EC_UPDATED_BY=:updated_by, EC_PIPELINE_RUN_ID=:pipeline_run_id, EC_TASK_RUN_ID=:task_run_id, EC_PIPELINE_ID=:pipeline_id, EC_PROTECTION_REQUEST_ID=:protection_request_id WHEN NOT MATCHED AND s.__etl_insert_version THEN INSERT (id, name, amount, EC_ROW_HASH, EC_PIPELINE_RUN_ID, EC_PIPELINE_ID, EC_TASK_RUN_ID, EC_CREATED_AT, EC_CREATED_BY, EC_UPDATED_AT, EC_UPDATED_BY, EC_DELETE_FLAG, EC_ACTIVE_FLAG, EC_ROW_ID, EC_PROTECTION, EC_ROW_FINGERPRINT, EC_PROTECTION_REQUEST_ID) VALUES (s.id, s.name, s.amount, s.EC_ROW_HASH, :pipeline_run_id, :pipeline_id, :task_run_id, :now, :updated_by, :now, :updated_by, 'N', 'Y', s.__etl_new_row_id, :protection_baseline, lower(to_hex(md5(to_utf8(CASE WHEN s.id IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(s.id AS VARCHAR)) AS VARCHAR) || ':' || CAST(s.id AS VARCHAR) END || CASE WHEN s.name IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(s.name AS VARCHAR)) AS VARCHAR) || ':' || CAST(s.name AS VARCHAR) END || CASE WHEN s.amount IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(CAST(s.amount AS DECIMAL(10,2)) AS VARCHAR)) AS VARCHAR) || ':' || CAST(CAST(s.amount AS DECIMAL(10,2)) AS VARCHAR) END || CASE WHEN CAST(:protection_baseline AS VARCHAR) IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(CAST(:protection_baseline AS VARCHAR) AS VARCHAR)) AS VARCHAR) || ':' || CAST(CAST(:protection_baseline AS VARCHAR) AS VARCHAR) END)))), NULL);

DROP TABLE IF EXISTS lake.sales.etl_stage_7_golden_1;

DROP TABLE IF EXISTS lake.sales.etl_scd2_ids_7_golden_2;

-- delete_rows
SELECT EC_PROTECTION AS protection FROM lake.sales.orders WHERE EC_PROTECTION IS NOT NULL AND EC_PROTECTION NOT LIKE :baseline LIMIT 1;

CREATE TABLE lake.sales.etl_stage_7_golden_1 AS SELECT 1 AS id;

SELECT COALESCE(SUM(n), 0) AS source_rows, COALESCE(SUM(n - 1), 0) AS duplicate_rows, COALESCE(SUM(CASE WHEN k0 IS NULL THEN n ELSE 0 END), 0) AS null_keys, COALESCE(SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END), 0) AS duplicate_keys  FROM (SELECT id AS k0, COUNT(*) AS n FROM lake.sales.etl_stage_7_golden_1 GROUP BY id) counted;

MERGE INTO lake.sales.orders t USING (SELECT id FROM lake.sales.etl_stage_7_golden_1 GROUP BY id) s ON t.id=s.id WHEN MATCHED AND (t.EC_ACTIVE_FLAG='Y' AND t.EC_DELETE_FLAG='N') THEN UPDATE SET EC_DELETE_FLAG='Y', EC_ACTIVE_FLAG='N', EC_UPDATED_AT=:now, EC_PIPELINE_RUN_ID=:pipeline_run_id, EC_PIPELINE_ID=:pipeline_id, EC_TASK_RUN_ID=:task_run_id, EC_UPDATED_BY=:updated_by;

DROP TABLE IF EXISTS lake.sales.etl_stage_7_golden_1;

-- delete_rows_hard
SELECT EC_PROTECTION AS protection FROM lake.sales.orders WHERE EC_PROTECTION IS NOT NULL AND EC_PROTECTION NOT LIKE :baseline LIMIT 1;

CREATE TABLE lake.sales.etl_stage_7_golden_1 AS SELECT 1 AS id;

SELECT COALESCE(SUM(n), 0) AS source_rows, COALESCE(SUM(n - 1), 0) AS duplicate_rows, COALESCE(SUM(CASE WHEN k0 IS NULL THEN n ELSE 0 END), 0) AS null_keys, COALESCE(SUM(CASE WHEN n > 1 THEN 1 ELSE 0 END), 0) AS duplicate_keys  FROM (SELECT id AS k0, COUNT(*) AS n FROM lake.sales.etl_stage_7_golden_1 GROUP BY id) counted;

SELECT DISTINCT lower(to_hex(md5(to_utf8(CASE WHEN t.id IS NULL THEN 'N' ELSE 'V' || CAST(LENGTH(CAST(t.id AS VARCHAR)) AS VARCHAR) || ':' || CAST(t.id AS VARCHAR) END)))) AS key_hash FROM lake.sales.orders t WHERE EXISTS (SELECT 1 FROM lake.sales.etl_stage_7_golden_1 s WHERE t.id=s.id) AND t.EC_PROTECTION IS NOT NULL;

MERGE INTO lake.sales.orders t USING (SELECT DISTINCT id FROM lake.sales.etl_stage_7_golden_1) s ON t.id=s.id WHEN MATCHED THEN DELETE;

DROP TABLE IF EXISTS lake.sales.etl_stage_7_golden_1;

-- drop_table
DROP TABLE lake.sales.orders;

-- create_view
CREATE OR REPLACE VIEW lake.sales.orders AS SELECT 1 AS id, 'a' AS name, CAST(2.50 AS DECIMAL(10,2)) AS amount;

-- setup_table
CREATE TABLE lake.sales.orders (id BIGINT NOT NULL, name VARCHAR, amount DECIMAL(10,2), EC_PIPELINE_RUN_ID BIGINT, EC_PIPELINE_ID BIGINT, EC_TASK_RUN_ID BIGINT, EC_ROW_HASH VARCHAR(32), EC_CREATED_AT TIMESTAMP(6) WITH TIME ZONE, EC_CREATED_BY VARCHAR(255), EC_UPDATED_AT TIMESTAMP(6) WITH TIME ZONE, EC_UPDATED_BY VARCHAR(255), EC_DELETE_FLAG VARCHAR(1), EC_ACTIVE_FLAG VARCHAR(1), EC_PROTECTION VARCHAR, EC_ROW_FINGERPRINT VARCHAR(32), EC_PROTECTION_REQUEST_ID VARCHAR(36), EC_ROW_ID BIGINT);
