-- Monitor: every calendar with its active holidays, read once for all schedules.
SELECT c.CALENDAR_ID AS calendar_id, c.CALENDAR_CODE AS calendar_code,
       c.WEEKEND_DAYS AS weekend_days, c.ACTIVE_FLAG AS active_flag,
       h.HOLIDAY_DATE AS holiday_date, h.HOLIDAY_NAME AS holiday_name
FROM CFG_CALENDARS c
LEFT JOIN CFG_CALENDAR_HOLIDAYS h ON h.CALENDAR_ID=c.CALENDAR_ID AND h.ACTIVE_FLAG='Y'
ORDER BY c.CALENDAR_ID, h.HOLIDAY_DATE
