-- 0025_slot_phase — human slots in phase modals (v7.0.5 fix, 2026-12-18).
--
-- Option B (user ruled): qa (Qn) and decisions (Dn) gain a phase column,
-- stamped at creation from the task's current phase (ask_qa /
-- fill_decision), matching reviews.phase which Fn already had. Existing
-- rows stay NULL = unphased, shown in task detail only, never guessed
-- into a phase modal. Board phase modals show their slots
-- last-updated first; task detail keeps the complete list.

ALTER TABLE qa ADD COLUMN IF NOT EXISTS phase varchar;
ALTER TABLE decisions ADD COLUMN IF NOT EXISTS phase varchar;
