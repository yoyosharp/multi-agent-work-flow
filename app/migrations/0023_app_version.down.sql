-- 0023_app_version down: the version goes back to 7.0.4.
UPDATE app_meta SET meta_value = '7.0.4' WHERE meta_key = 'app_version';
