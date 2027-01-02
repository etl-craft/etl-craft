SELECT LOCK_KEY AS lock_key FROM SYS_RESOURCE_LOCKS
WHERE LOCK_KEY=:key
    AND HOLDER_ID=:holder
    AND LEASE_OWNER_ID=:owner
    AND LEASE_EXPIRES_AT>(strftime('%Y-%m-%d %H:%M:%f',
    'now') || '000+00:00')
