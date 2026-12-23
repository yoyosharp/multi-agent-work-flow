-- 0033_close_evidence_deadlock — plane template line (2026-12-23).
-- Ratify demanded previous-phase close evidence for every phase, but
-- only tool-check gates produce gate-command evidence; a plan phase
-- (human decision) transitioned to impl deadlocked every later claim.
-- Code fix: ratify scopes the demand to tool-check previous phases,
-- transition refuses leaving a tool-check phase without evidence, and
-- closecheck(phase=...) records earlier-phase evidence (recovery).
-- This migration carries the template wording only; idempotent.

UPDATE agent_roles
SET template = template || E'\n\nClose evidence: only tool-check gates (e.g. unit-test-close) produce gate-command close evidence — record it with closecheck before transitioning out of such a phase; transition refuses without it. Human-decision and plane-check phases close on their verdict, no closecheck needed. If a tool-check phase was advanced past without evidence, recover with closecheck(task_id=..., phase=''<earlier phase>'', evidence={...}) — plane-only, audited, idempotent; never raw-edit the DB to unblock a claim.',
    updated_by = 'system'
WHERE name = 'plane'
  AND template NOT LIKE '%Close evidence: only tool-check%';
