-- 0055 down: restore prior plane/worker template wording.
UPDATE agent_roles SET template =
 replace(replace(replace(replace(replace(replace(template,
  'Read scoping: pass your agent_id on reads — scoped to your project; cross-project refused by name, do not retry around it. Project notes: boot_state.project_notes is standing project guidance — follow it; record durable guidance via load_config(project_id,''project_notes'',note) (appends, deduped).',
  'Read scoping: pass your agent_id on reads — scoped to your project; cross-project refused by name, do not retry around it.'),
  'Empty => say so at boot (no push wake).',
  'Empty variable => say so at boot (no push wake).'),
  'Never reverse-engineer a tool contract from source/seeds/DB.',
  'Never read app source/seeds/DB to reverse-engineer a tool contract; errors are the contract.'),
  'ON_STALE (parked override): on boot report from task list only (status, idle time, pending gate), no detail verify, until human touches them.',
  'ON_STALE is the parked override status: on boot, do not verify their detail — report them from the task list only (status, idle time, pending gate if any) until the human touches them again.'),
  'Recovery: re-register, resume heartbeats, re-read state;',
  'Recovery: agents re-register (register_agent), resume heartbeats, re-read state first;'),
  'Must not: decide_transition is yours to call (tool executes, you decide).',
  'What you must not do: no decide_transition is wrong — that one is yours to call, but the tool executes and you decide.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane';
UPDATE agent_roles SET template =
 replace(replace(replace(template,
  'Read scoping: pass your agent_id on reads — scoped to your declared project; cross-project refused by name, do not retry around it. Project notes: boot_state/assembled project_notes is standing project guidance — follow it.',
  'Read scoping: pass your agent_id on read tools (list_tasks, get_task, get_notices, get_inbox, status, metrics) — reads are scoped to your declared project; a cross-project read is refused by name, do not retry around it.'),
  'Never reverse-engineer a tool contract from source/seeds/DB.',
  'Never read app source/seeds/DB to reverse-engineer a tool contract; errors are the contract.'),
  'Must not: no decide_transition (plane decides; tool executes).',
  'What you must not do: no decide_transition (the plane decides; the tool executes).'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='worker';
