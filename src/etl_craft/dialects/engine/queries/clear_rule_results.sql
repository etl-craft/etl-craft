-- Clear the active flags of :business_rule_id on :keys.
UPDATE AUD_BUSINESS_RULE_FLAGS
SET ACTIVE_FLAG = 'N', ENDED_AT = :now
WHERE BUSINESS_RULE_ID = :business_rule_id
    AND ACTIVE_FLAG = 'Y'
    AND FLAGGED_KEY IN (SELECT value AS business_rule_key
FROM json_each(:keys))
