INSERT INTO AUD_PROTECTION_EVENTS
(PROJECT_ID,TARGET_NAME,REQUEST_ID,ATTEMPT_ID,EVENT_TYPE,KEY_HASH,COLUMN_NAMES,VALUE_HASHES,STATUS,
 CREATED_BY,CREATED_AT,RECOVERING_ATTEMPT_ID,RECOVERED_BY,UPLOAD_ID,PRIVACY_KEY_CHECK)
VALUES (:project_id,:target,:request_id,:attempt_id,:kind,:key_hash,:columns,:hashes,:status,
 :actor,:now,:recovering_attempt,:recovery_actor,:upload_id,:key_check)
