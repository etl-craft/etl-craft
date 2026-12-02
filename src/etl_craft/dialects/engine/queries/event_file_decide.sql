INSERT INTO AUD_EVENT_FILE_DECISIONS (TASK_ID,
    FILE_PATH,
    VALIDATION_TASK_RUN_ID,
    SHA256,
    SIZE_BYTES,
    STATUS,
    REASON)
VALUES (:task_id,:file_path,:validation_task_run_id,:sha256,:size_bytes,:status,:reason)
