SELECT ROLE_ID AS role_id,
    ROLE_NAME AS name,
    DESCRIPTION AS description,
    BUILT_IN_FLAG AS built_in,
    ACTIVE_FLAG AS active_flag
FROM CFG_ROLES
ORDER BY ROLE_NAME
