-- Target tables written by tasks whose lineage could not be confirmed; their siblings' edges are
-- withheld.
SELECT DISTINCT TARGET_TABLE_ID AS target_table_id
FROM CFG_TASKS
WHERE TASK_ID IN :task_ids AND TARGET_TABLE_ID IS NOT NULL
