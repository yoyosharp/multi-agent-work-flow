-- 0035 down: drop the spawn retry-state columns. Idempotent.

ALTER TABLE notices DROP COLUMN IF EXISTS spawn_attempts;
ALTER TABLE notices DROP COLUMN IF EXISTS spawn_next_retry_at;
ALTER TABLE notices DROP COLUMN IF EXISTS spawn_dead_letter;
ALTER TABLE notices DROP COLUMN IF EXISTS spawn_cancelled;
