-- The credentials an attempt was issued, once its process is known to have ended: nothing may
-- use them any more.
UPDATE CFG_API_TOKENS SET REVOKED_AT = :now, ACTIVE_FLAG = 'N'
WHERE ATTEMPT_ID = :attempt_id AND REVOKED_AT IS NULL
