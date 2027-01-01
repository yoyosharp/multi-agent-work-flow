-- 0055: project_notes standing project guidance in plane/worker
-- templates (boot_state delivery + load_config append), offset by
-- wording trims so template budgets hold. No schema change: notes
-- live in the existing config table, project scope.
UPDATE agent_roles SET template =
 replace(replace(replace(replace(replace(replace(template,
  'What you must not do: no decide_transition is wrong — that one is yours to call, but the tool executes and you decide.',
  'Must not: decide_transition is yours to call (tool executes, you decide).'),
  'Recovery: agents re-register (register_agent), resume heartbeats, re-read state first;',
  'Recovery: re-register, resume heartbeats, re-read state;'),
  'ON_STALE is the parked override status: on boot, do not verify their detail — report them from the task list only (status, idle time, pending gate if any) until the human touches them again.',
  'ON_STALE (parked override): on boot report from task list only (status, idle time, pending gate), no detail verify, until human touches them.'),
  'Never read app source/seeds/DB to reverse-engineer a tool contract; errors are the contract.',
  'Never reverse-engineer a tool contract from source/seeds/DB.'),
  'Empty variable => say so at boot (no push wake).',
  'Empty => say so at boot (no push wake).'),
  'Read scoping: pass your agent_id on reads — scoped to your project; cross-project refused by name, do not retry around it.',
  'Read scoping: pass your agent_id on reads — scoped to your project; cross-project refused by name, do not retry around it. Project notes: boot_state.project_notes is standing project guidance — follow it; record durable guidance via load_config(project_id,''project_notes'',note) (appends, deduped).'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane';
UPDATE agent_roles SET template =
 replace(replace(replace(template,
  'What you must not do: no decide_transition (the plane decides; the tool executes).',
  'Must not: no decide_transition (plane decides; tool executes).'),
  'Never read app source/seeds/DB to reverse-engineer a tool contract; errors are the contract.',
  'Never reverse-engineer a tool contract from source/seeds/DB.'),
  'Read scoping: pass your agent_id on read tools (list_tasks, get_task, get_notices, get_inbox, status, metrics) — reads are scoped to your declared project; a cross-project read is refused by name, do not retry around it.',
  'Read scoping: pass your agent_id on reads — scoped to your declared project; cross-project refused by name, do not retry around it. Project notes: boot_state/assembled project_notes is standing project guidance — follow it.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='worker';
