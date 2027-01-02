INSERT INTO AUD_SCRATCH_LEFTOVERS (
    PROJECT_ID, TARGET_KEY, TARGET_NAME, SCRATCH_OBJECT, EVENT_TYPE,
    ATTEMPT_ID, TASK_RUN_ID, ERROR_MESSAGE, CREATED_BY, CREATED_BY_TYPE, CREATED_AT
) VALUES (
    :project_id, :target_key, :target_id, :scratch_object, :event_kind,
    :attempt_id, :task_run_id, :error_message, :actor, :actor_kind, :now
)
