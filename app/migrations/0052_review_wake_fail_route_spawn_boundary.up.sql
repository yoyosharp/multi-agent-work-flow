-- 0052: plane template sync for review-wake reminder + spawn boundary
-- (2026-12-30 defects). Code changes carry the mechanics: aged
-- unrecorded review slots wake the plane, impl -> fix FAIL edge,
-- spawn only at current claimable phase, guard $null, Windows
-- .cmd prompt via stdin, WORKFLOW_MCP_ROLE on spawn.
UPDATE agent_roles SET template =
 replace(replace(template,
  'While it flies, its completion wakes you — never wait_agent, sleep, or poll;',
  'While flying, never wait_agent, sleep, or poll; unrecorded slot wakes you;'),
  'a dead routed_to is refused, spawn/route live.',
  'a dead routed_to is refused; spawn only at current claimable phase, else route live.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane';
