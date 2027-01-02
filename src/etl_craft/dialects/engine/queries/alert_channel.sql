SELECT CHANNEL_ID AS channel_id,
    CHANNEL_NAME AS channel_name,
    CHANNEL_TYPE AS kind,
    URL_SECRET AS url_secret,
    SIGNING_SECRET AS signing_secret,
    RECIPIENTS AS recipients,
    ACTIVE_FLAG AS active_flag,
    DEFAULT_ALERT_ON AS default_alert_on
FROM CFG_ALERT_CHANNELS
WHERE PROJECT_ID=:project_id AND CHANNEL_NAME=:channel_name
