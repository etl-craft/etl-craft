-- Forget the lineage stored for the tasks in :task_ids.
DELETE FROM SYS_LINEAGE_CACHE WHERE TASK_ID IN :task_ids
