-- Flag :business_rule_key for :business_rule_id, found by :business_rule_run_id.
INSERT INTO AUD_BUSINESS_RULE_FLAGS (
    BUSINESS_RULE_RUN_ID, BUSINESS_RULE_ID, FLAGGED_KEY, TARGET_CATALOG_NAME,
    TARGET_SCHEMA_NAME, TARGET_TABLE_NAME, STATUS, ACTIVE_FLAG, STARTED_AT
)
VALUES (:business_rule_run_id, :business_rule_id, :business_rule_key, :target_catalog_name,
        :target_schema_name, :target_table_name, :status, 'Y', :now)
