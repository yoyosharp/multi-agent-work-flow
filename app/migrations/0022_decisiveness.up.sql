-- 0022_decisiveness — Qn/Dn/Fn decisiveness protocol (v7.0.5).
--
-- First form evolution, v0 -> v1, under the migration-only rule: each
-- seed form gains a v1 row carrying the slot_policy (which slot types
-- are agent-resolvable first, evidence required, human triggers).
-- Granted tasks keep their recorded form version (v0 tasks carry no
-- policy and are grandfathered); ungranted tasks adapt at boot / new
-- tasks take the latest form. Snippet-review Fn stays human-final
-- (human adjudication is its DONE criterion).
--
-- slot_attempts: structured escalation attempt rows (worker attempt,
-- plane attempt, outcome each). slot_resolutions: the ledger —
-- resolved_by / evidence / confidence (low/medium/high), status
-- adopted / escalated / overridden. Enforcement sits on the agent
-- surfacing action, never on the human fill.

ALTER TABLE forms ADD COLUMN IF NOT EXISTS slot_policy text NOT NULL DEFAULT '{}';

CREATE TABLE IF NOT EXISTS slot_attempts (
    attempt_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id varchar NOT NULL REFERENCES tasks (task_id) ON DELETE CASCADE,
    slot_type varchar NOT NULL,
    slot_ref varchar NOT NULL,
    attempted_by varchar NOT NULL,
    outcome varchar NOT NULL,
    summary text,
    evidence text,
    confidence varchar,
    created_at bigint NOT NULL,
    created_by varchar NOT NULL DEFAULT 'system',
    updated_at bigint NOT NULL,
    updated_by varchar NOT NULL DEFAULT 'system'
);
CREATE INDEX IF NOT EXISTS slot_attempts_task_idx
    ON slot_attempts (task_id, slot_type, slot_ref);

CREATE TABLE IF NOT EXISTS slot_resolutions (
    resolution_id int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    task_id varchar NOT NULL REFERENCES tasks (task_id) ON DELETE CASCADE,
    slot_type varchar NOT NULL,
    slot_ref varchar NOT NULL,
    summary text,
    resolution text,
    resolved_by varchar NOT NULL,
    evidence text,
    confidence varchar,
    status varchar NOT NULL DEFAULT 'adopted',
    created_at bigint NOT NULL,
    created_by varchar NOT NULL DEFAULT 'system',
    updated_at bigint NOT NULL,
    updated_by varchar NOT NULL DEFAULT 'system'
);
CREATE INDEX IF NOT EXISTS slot_resolutions_task_idx
    ON slot_resolutions (task_id, resolved_by);

INSERT INTO forms (form_id, form_version, schema_version, phases, gates,
                   artifacts, charter_requirements, done_criteria, carve_outs,
                   slot_policy, created_at, created_by, updated_at, updated_by)
SELECT form_id, 1, schema_version, phases, gates, artifacts,
       charter_requirements, done_criteria, carve_outs,
       '{"Q": {"agent_resolvable_first": true, "attempts_required": ["worker", "plane"], "evidence_required": true, "human_triggers": ["human-only-info"], "rule": "Worker attempts first (charter, code, docs, prior artifacts); plane attempts second (cross-task context). The A-slot prompts the human only if both fail, or the answer is human-only information (preference, external fact, business intent)."}, "D": {"agent_resolvable_first": true, "attempts_required": ["worker", "plane"], "evidence_required": true, "human_triggers": ["tied-qn-unsettled", "irreversible", "high-risk"], "rule": "Agent proposes decision + default + rationale. Reversible and low-risk: adopted without prompting, recorded. A plan Dn needs human fill only when tied to a Qn and the Qn fill does not settle it; irreversible/high-risk Dn (schema, public contract, deletion) always surfaces."}, "F": {"agent_resolvable_first": true, "attempts_required": ["worker", "plane"], "evidence_required": true, "human_triggers": ["contested", "criterion-waiving-deferral"], "rule": "Worker proposes verdict (fix/defer/waive + reason), plane verifies against evidence. Human sees only contested findings or deferrals that waive a charter criterion."}}', created_at, 'system', created_at, 'system'
FROM forms WHERE form_id = 'feature' AND form_version = 0
ON CONFLICT (form_id, form_version) DO NOTHING;

INSERT INTO forms (form_id, form_version, schema_version, phases, gates,
                   artifacts, charter_requirements, done_criteria, carve_outs,
                   slot_policy, created_at, created_by, updated_at, updated_by)
SELECT form_id, 1, schema_version, phases, gates, artifacts,
       charter_requirements, done_criteria, carve_outs,
       '{"Q": {"agent_resolvable_first": true, "attempts_required": ["worker", "plane"], "evidence_required": true, "human_triggers": ["human-only-info"], "rule": "Worker attempts first (charter, code, docs, prior artifacts); plane attempts second (cross-task context). The A-slot prompts the human only if both fail, or the answer is human-only information (preference, external fact, business intent)."}, "D": {"agent_resolvable_first": true, "attempts_required": ["worker", "plane"], "evidence_required": true, "human_triggers": ["tied-qn-unsettled", "irreversible", "high-risk"], "rule": "Agent proposes decision + default + rationale. Reversible and low-risk: adopted without prompting, recorded. A plan Dn needs human fill only when tied to a Qn and the Qn fill does not settle it; irreversible/high-risk Dn (schema, public contract, deletion) always surfaces."}, "F": {"agent_resolvable_first": true, "attempts_required": ["worker", "plane"], "evidence_required": true, "human_triggers": ["contested", "criterion-waiving-deferral"], "rule": "Worker proposes verdict (fix/defer/waive + reason), plane verifies against evidence. Human sees only contested findings or deferrals that waive a charter criterion."}}', created_at, 'system', created_at, 'system'
FROM forms WHERE form_id = 'bugfix' AND form_version = 0
ON CONFLICT (form_id, form_version) DO NOTHING;

INSERT INTO forms (form_id, form_version, schema_version, phases, gates,
                   artifacts, charter_requirements, done_criteria, carve_outs,
                   slot_policy, created_at, created_by, updated_at, updated_by)
SELECT form_id, 1, schema_version, phases, gates, artifacts,
       charter_requirements, done_criteria, carve_outs,
       '{"Q": {"agent_resolvable_first": true, "attempts_required": ["worker", "plane"], "evidence_required": true, "human_triggers": ["human-only-info"], "rule": "Worker attempts first (charter, code, docs, prior artifacts); plane attempts second (cross-task context). The A-slot prompts the human only if both fail, or the answer is human-only information (preference, external fact, business intent)."}, "D": {"agent_resolvable_first": true, "attempts_required": ["worker", "plane"], "evidence_required": true, "human_triggers": ["tied-qn-unsettled", "irreversible", "high-risk"], "rule": "Agent proposes decision + default + rationale. Reversible and low-risk: adopted without prompting, recorded. A plan Dn needs human fill only when tied to a Qn and the Qn fill does not settle it; irreversible/high-risk Dn (schema, public contract, deletion) always surfaces."}, "F": {"agent_resolvable_first": false, "attempts_required": ["worker", "plane"], "evidence_required": true, "human_triggers": ["contested", "criterion-waiving-deferral"], "rule": "Human adjudication is this form''s DONE criterion: Fn stays human-final. Agents record verdict proposals; the human adjudicates."}}', created_at, 'system', created_at, 'system'
FROM forms WHERE form_id = 'snippet-review' AND form_version = 0
ON CONFLICT (form_id, form_version) DO NOTHING;

-- Plane/worker template sync: templates describe, forms enforce.
UPDATE agent_roles SET template = template || E'\n\nDecisiveness (Qn/Dn/Fn, form v1): agents resolve what they can; only the residue prompts the human. When a worker surfaces a slot, check the escalation record first — your failed attempt is the second half of it (resolve_slot outcome=''failed'' with what you checked). Self-resolutions you verify go in the ledger (resolve_slot outcome=''resolved'', evidence + confidence). Escalate to the human only when worker + plane attempts both failed, or a declared human trigger applies (human-only information; irreversible/high-risk Dn; contested or criterion-waiving Fn; plan Dn tied to an unsettled Qn). Never prompt the human for a slot an agent can settle; the human may still fill anything, anytime.',
       workflow_version = '7.0.5'
WHERE name = 'plane' AND template NOT LIKE '%Decisiveness (Qn/Dn/Fn%';
UPDATE agent_roles SET template = template || E'\n\nDecisiveness (Qn/Dn/Fn, form v1): resolve what you can before asking. Qn: check charter, code, docs, prior artifacts first. Dn: propose decision + default + rationale; reversible low-risk decisions are adopted without prompting. Fn: propose the verdict with evidence. Record every attempt with resolve_slot (outcome=''failed'' when you cannot settle it, ''resolved'' with evidence + confidence when you can). ask_qa / escalation to the human is refused until worker + plane failed attempts are on record, unless the answer is human-only information or another declared human trigger applies.',
       workflow_version = '7.0.5'
WHERE name = 'worker' AND template NOT LIKE '%Decisiveness (Qn/Dn/Fn%';

-- Worker watch ladder (live defect 2026-12-18): the worker template had
-- no ladder discipline, so a worker polled every 3 minutes overnight.
-- Same mechanics as the plane: HOT 3, WATCH 10 after BACKOFF_AFTER 3
-- no-change checks, IDLE cap 30 while idle-blocked, re-register on
-- transitions, delete at phase end.
UPDATE agent_roles
SET template = replace(template, 'Watch duty: while you hold a claim, register a durable recurring wake with your harness scheduler (Claude: CronCreate, every 3 minutes) to heartbeat and check get_notices / get_inbox for gate decisions and plane messages; verify it exists (CronList) right after claiming, delete it when the phase ends, keep it while idle-blocked. Nothing wakes you otherwise — a RELEASED decision sits unread until you poll. If your harness has no scheduler, tell the human; do not silently run wake-less.', 'Watch duty (ladder discipline, same as the plane): while you hold a claim, register a durable recurring wake with your harness scheduler (Claude: CronCreate, durable) to heartbeat and check get_notices / get_inbox for gate decisions and plane messages. Start HOT every 3 minutes on claim and on any state change; step down to WATCH every 10 minutes after BACKOFF_AFTER 3 no-change checks; while idle-blocked keep stepping down to the IDLE cap of 30 minutes — never sit at 3 minutes overnight. Re-register (delete + CronCreate) on each ladder transition; verify it exists (CronList) right after claiming and after each re-register; delete it when the phase ends. Nothing wakes you otherwise — a RELEASED decision sits unread until you poll. If your harness has no scheduler, tell the human; do not silently run wake-less.')
WHERE name = 'worker';
