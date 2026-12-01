-- Forget the lineage stored for the tasks in :task_ids.
DELETE FROM AUD_COLUMN_LINEAGE WHERE TASK_ID IN :task_ids
