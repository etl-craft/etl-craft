INSERT INTO AUD_AGENT_REQUEST_RECEIPTS (
    CREDENTIAL_TOKEN_ID, REQUEST_KEY, COMPLETED, ACTION, REQUEST_SHA256, ATTEMPT_ID,
    CREDENTIAL_SHA256, RESULT, CREATED_BY, CREATED_BY_KIND, CREATED_AT, RETRY_UNTIL
) VALUES (
    :credential_token_id, :request_key, :completed, :action, :request_sha256, :attempt_id,
    :credential_sha256, :result, :actor, :actor_kind, :now, :retry_until
)
