-- Engaged users: active users with >= 10 min of sessions in the month,
-- or sessions on >= 3 distinct days. NULL = not computed yet; the stats
-- page recomputes those months.
ALTER TABLE monthly_active_users_cache
ADD COLUMN engaged_users INT NULL DEFAULT NULL;
