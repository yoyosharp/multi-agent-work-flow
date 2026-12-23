-- 0035_spawn_retry — spawn fail-fast state (2026-12-23, fix-plan A1).
--
-- Spawn notices gain queryable retry state: attempts, next-retry time
-- (exponential backoff), dead-letter and cancelled flags. A missing
-- harness exec dead-letters with zero retry plus a board-visible
-- spawn_unavailable notice; a failed spawn backs off and dead-letters
-- after 5 attempts (spawn_dead_letter notice); a spawn whose target
-- phase closed is cancelled, never attempted. The notice body mirrors
-- attempts/last_error for the board. Idempotent.

ALTER TABLE notices ADD COLUMN IF NOT EXISTS spawn_attempts int NOT NULL DEFAULT 0;
ALTER TABLE notices ADD COLUMN IF NOT EXISTS spawn_next_retry_at bigint;
ALTER TABLE notices ADD COLUMN IF NOT EXISTS spawn_dead_letter boolean NOT NULL DEFAULT false;
ALTER TABLE notices ADD COLUMN IF NOT EXISTS spawn_cancelled boolean NOT NULL DEFAULT false;

-- Backfill attempts recorded in the body by the pre-0035 retry loop.
UPDATE notices
SET spawn_attempts = COALESCE((body::jsonb ->> 'attempts')::int, 0)
WHERE notice_type = 'spawn'
  AND spawn_attempts = 0
  AND body::jsonb ? 'attempts';
