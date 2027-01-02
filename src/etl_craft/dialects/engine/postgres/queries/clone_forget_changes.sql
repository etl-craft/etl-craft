-- Passes over a row that a writer holds: waiting for one could end in a deadlock with it.
-- A mirror that registers again meanwhile needs its changes; locking its state shows that.
WITH abandoned AS (
 SELECT c.MIRROR_ID AS mirror_id, c.TABLE_NAME AS table_name, c.ROW_KEY AS row_key
 FROM SYS_CLONE_TABLES s
 JOIN SYS_CLONE_CHANGES c ON c.MIRROR_ID=s.MIRROR_ID AND c.TABLE_NAME=s.TABLE_NAME
 WHERE s.COPIED_AT IS NULL OR s.COPIED_AT<:cutoff
 LIMIT :limit
 FOR UPDATE OF c SKIP LOCKED FOR SHARE OF s SKIP LOCKED
)
DELETE FROM SYS_CLONE_CHANGES c USING abandoned a
WHERE c.MIRROR_ID=a.mirror_id AND c.TABLE_NAME=a.table_name AND c.ROW_KEY=a.row_key
