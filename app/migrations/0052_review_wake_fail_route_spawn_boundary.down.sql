-- 0052 down: restore prior plane template wording.
UPDATE agent_roles SET template =
 replace(replace(template,
  'While flying, never wait_agent, sleep, or poll; unrecorded slot wakes you;',
  'While it flies, its completion wakes you — never wait_agent, sleep, or poll;'),
  'a dead routed_to is refused; spawn only at current claimable phase, else route live.',
  'a dead routed_to is refused, spawn/route live.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane';
