-- 0025_slot_phase down: drop the slot phase columns.
ALTER TABLE decisions DROP COLUMN IF EXISTS phase;
ALTER TABLE qa DROP COLUMN IF EXISTS phase;
