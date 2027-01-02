INSERT INTO SYS_AGENT_REQUEST_RECEIPTS (
    CREDENTIAL_TOKEN_ID, REQUEST_KEY, COMPLETED_FLAG, ACTION, REQUEST_SHA256, ATTEMPT_ID,
    CREDENTIAL_SHA256, RESULT, CREATED_BY, CREATED_BY_TYPE, CREATED_AT, RETRY_UNTIL
) VALUES (
    :credential_token_id, :request_key, CASE WHEN :completed THEN 'Y' ELSE 'N' END, :action,
    :request_sha256, :attempt_id,
    :credential_sha256, :result, :actor, :actor_kind, :now, :retry_until
)
