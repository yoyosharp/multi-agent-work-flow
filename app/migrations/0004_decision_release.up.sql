-- 0004_decision_release: the release machine (design §5.4, feature 14).
-- Decisions carry their release state (HELD -> RELEASED -> CONSUMED) so the
-- plane reads the state instead of interpreting release. A HELD decision
-- does not satisfy a gate; only RELEASED / CONSUMED does.
-- Rows recorded before this migration (direct inserts by tests / the plane)
-- were already acted on, so they are RELEASED; new rows default to HELD.

ALTER TABLE decisions ADD COLUMN status varchar NOT NULL DEFAULT 'HELD';
ALTER TABLE decisions ADD CONSTRAINT decisions_status_check
    CHECK (status IN ('HELD', 'RELEASED', 'CONSUMED'));
UPDATE decisions SET status = 'RELEASED';
CREATE INDEX IF NOT EXISTS decisions_gate_status_idx
    ON decisions (task_id, gate, status);
