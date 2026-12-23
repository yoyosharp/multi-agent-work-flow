-- 0006_status_cancel up: rename the CANCELLED status to CANCEL in the rows
-- already seeded / recorded (wording only, user 2026-12-09 — the design
-- doc, the draft, and the use case table already said CANCEL; the DBML and
-- the implementation said CANCELLED). Fresh installs seed CANCEL directly
-- (seeds/transitions.json), so these UPDATEs are no-ops there.

UPDATE transitions SET to_status = 'CANCEL' WHERE to_status = 'CANCELLED';
UPDATE transitions SET from_status = 'CANCEL' WHERE from_status = 'CANCELLED';
UPDATE tasks SET status = 'CANCEL' WHERE status = 'CANCELLED';
