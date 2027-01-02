UPDATE CFG_ALERT_CHANNELS
SET CHANNEL_TYPE=:kind,
    URL_SECRET=:url_secret,
    SIGNING_SECRET=:signing_secret,
    RECIPIENTS=:recipients,
    DEFAULT_ALERT_ON=:default_alert_on,
    ACTIVE_FLAG='Y'
WHERE PROJECT_ID=:project_id AND CHANNEL_NAME=:name
