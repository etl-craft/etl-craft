-- The keys :business_rule_id currently flags.
SELECT FLAGGED_KEY AS business_rule_key
FROM AUD_BUSINESS_RULE_FLAGS
WHERE BUSINESS_RULE_ID = :business_rule_id AND ACTIVE_FLAG = 'Y'
