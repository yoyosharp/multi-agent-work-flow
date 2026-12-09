-- 0004_decision_release down: remove the release state from decisions.

DROP INDEX IF EXISTS decisions_gate_status_idx;
ALTER TABLE decisions DROP CONSTRAINT IF EXISTS decisions_status_check;
ALTER TABLE decisions DROP COLUMN IF EXISTS status;
