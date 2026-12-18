-- 0024_node_pause — node pause (v7.0.5 fix, 2026-12-18).
--
-- One mechanism to pause everything on a node cleanly, preparing for an
-- app update or a machine shutdown. /shutdown no longer existed in the
-- v7 declare set and the CLI shutdown stops the daemon only — a hard
-- stop, agents go stale ungracefully. The pause flag lives on the
-- nodes row, so it survives a daemon restart: update-then-boot comes
-- back still paused until the human releases it. Agents acknowledge
-- with agents.held_at (heartbeat held=true) after finishing the
-- current step; board/CLI show working / held / stale per agent.
-- Enforcement sits in the tools: while a node is paused, claim /
-- transition / spawn from agents on that node are refused; reads,
-- heartbeat, held reports, acks and finishing-step writes stay open,
-- and human board actions are never refused.

ALTER TABLE nodes ADD COLUMN IF NOT EXISTS paused boolean NOT NULL DEFAULT false;
ALTER TABLE nodes ADD COLUMN IF NOT EXISTS paused_at bigint;
ALTER TABLE nodes ADD COLUMN IF NOT EXISTS paused_by varchar;

ALTER TABLE agents ADD COLUMN IF NOT EXISTS held_at bigint;

-- Plane/worker template sync: templates describe, tools enforce.
UPDATE agent_roles SET template = template || E'\n\nNode pause (clean wind-down for update / machine shutdown): heartbeat and health_check carry node_paused. When your node is paused, finish the current step, write your handoff state (worklog / inbox), report held with heartbeat(held=true), and drop to the IDLE ladder cap — start no new work: claim, transition and spawn are refused while the node is paused, by design, not an error to work around. On resume (node_paused false again), re-read state before resuming orchestration; a held report from before the resume is cleared for you.',
       workflow_version = '7.0.5'
WHERE name = 'plane' AND template NOT LIKE '%Node pause (clean wind-down%';
UPDATE agent_roles SET template = template || E'\n\nNode pause (clean wind-down for update / machine shutdown): heartbeat carries node_paused. When your node is paused, finish the current step (submit_artifact / log_work for the step in hand stay open), write your handoff state, report held with heartbeat(held=true), and drop to the IDLE ladder cap — claim nothing new; claim is refused while the node is paused, by design, not an error to work around. On resume, re-read the task state before continuing.',
       workflow_version = '7.0.5'
WHERE name = 'worker' AND template NOT LIKE '%Node pause (clean wind-down%';
