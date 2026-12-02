INSERT INTO AUD_RUN_PARAMETER_OVERRIDES
(PIPELINE_RUN_ID,
    PROJECT_ID,
    REQUEST_KEY,
    REQUEST_DIGEST,
    OVERRIDES,
    CREATED_BY,
    CREATED_BY_KIND,
    CREATED_AT)
VALUES (:run_id,:project_id,:request_key,:request_digest,:overrides,:actor,:actor_kind,:now)
