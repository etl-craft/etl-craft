INSERT INTO AUD_SCRATCH_LEFTOVERS (
    PROJECT_ID, TARGET_KEY, TARGET_OBJECT, SCRATCH_OBJECT, EVENT_KIND,
    ATTEMPT_ID, TASK_RUN_ID, ERROR_MESSAGE, CREATED_BY, CREATED_BY_KIND, CREATED_AT
) VALUES (
    :project_id, :target_key, :target_object, :scratch_object, :event_kind,
    :attempt_id, :task_run_id, :error_message, :actor, :actor_kind, :now
)
