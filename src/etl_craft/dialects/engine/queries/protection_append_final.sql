WITH fencing AS ({{protection_read_fence}}), previous AS ({{protection_request}}),
 first_pending AS ({{protection_first_pending}})
INSERT INTO AUD_PROTECTION_EVENTS
(PROJECT_ID,TARGET_NAME,REQUEST_ID,ATTEMPT_ID,EVENT_TYPE,KEY_HASH,COLUMN_NAMES,VALUE_HASHES,STATUS,
 CREATED_BY,CREATED_AT,RECOVERING_ATTEMPT_ID,RECOVERED_BY,UPLOAD_ID,PRIVACY_KEY_CHECK)
SELECT :project_id,:target,:request_id,p.attempt_id,p.kind,NULL,'[]','[]',:status,
 COALESCE((SELECT u.UPLOADED_BY AS uploader FROM AUD_UPLOADS u WHERE u.UPLOAD_ID=p.upload_id),
 :actor),
 :now,NULL,NULL,p.upload_id,:key_check FROM previous p CROSS JOIN fencing f
WHERE f.live_attempt AND f.lock_owned AND p.final_status IS NULL AND p.kind<>'REHASH'
 AND (p.attempt_id=:attempt_id OR (p.attempt_id IS NULL AND CAST(:attempt_id AS bigint) IS NULL))
 AND NOT EXISTS (SELECT 1 AS earlier FROM first_pending q WHERE q.request_id<>:request_id)
RETURNING PROTECTION_EVENT_ID AS event_id
