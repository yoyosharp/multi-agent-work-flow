-- 0053: instruction fixes (2026-12-31 defects). Plane review
-- dispatch = harness-parallel, act on delivery (no return-
-- immediately/no-wait override); missing required artifact owner
-- routing (plane directives, worker submits/surfaces, both-idle
-- WAITING_FOR_REVIEW is a defect). Code: aged WAITING_FOR_REVIEW
-- + missing required artifact wakes plane/worker once per state.
UPDATE agent_roles SET template =
 replace(replace(replace(replace(replace(replace(template,
  'While flying, never wait_agent, sleep, or poll; unrecorded slot wakes you; do not re-read unchanged state on ticks.',
  'It runs in parallel (harness default); on delivery act at once; never poll ticks for it.'),
  'dispatch your own review-subagent via your harness subagent tool (Codex: spawn_agent; Claude: Agent/Task) and return immediately — never wait_agent, sleep, or poll; never workflow spawn();',
  'dispatch your own review-subagent via harness (Codex: spawn_agent; Claude: Agent/Task), in parallel; never workflow spawn(); on delivery act at once — record + transition/route;'),
  'stale or unclaimable directives are refused by name — rewrite, do not route around the refusal.',
  'stale or unclaimable directives are refused by name — rewrite, do not route around it. Missing required artifact: you own routing — directive the live worker naming artifact + duty, never wait silently; human-owned verdict => surface to human, still route worker parts. Both-idle WAITING_FOR_REVIEW is a defect, not a wait.'),
  'Watcher (plane-side, in this template — not a tool): health_check on schedule at WATCH, ladder discipline while active. A failed MCP call counts as a failed health check; 3 consecutive failed health checks = server down: all nodes go stale, no claiming/transitions on stale reads, no acting on cached state, tell the human. On recovery: agents re-register (register_agent), resume heartbeats, you re-read state before claims/transitions; the watcher stops once live + re-registered, restarts after 3 consecutive failures.',
  'Watcher (plane-side, not a tool): health_check at WATCH, ladder while active. Failed MCP call = failed check; 3 consecutive failed health checks = server down: all stale, no claims/transitions on stale reads, tell human. Recovery: agents re-register (register_agent), resume heartbeats, re-read state first; the watcher stops once live, restarts after 3 failures.'),
  'Tool errors: retry from the error message — it names the correct use and an example call. If still unclear, ask via Qn (ask_qa / the plane / the human). Never read app source, seeds, or the DB to reverse-engineer a tool contract; the tools and their error messages are the contract.',
  'Tool errors: retry from the error message (correct use + example). Still unclear => Qn. Never read app source/seeds/DB to reverse-engineer a tool contract; errors are the contract.'),
  'Read scoping: pass your agent_id on read tools (list_tasks, get_task, get_notices, get_inbox, status, metrics) — reads are scoped to your declared project; a cross-project read is refused by name, do not retry around it.',
  'Read scoping: pass your agent_id on reads — scoped to your project; cross-project refused by name, do not retry around it.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane';
UPDATE agent_roles SET template =
 replace(replace(template,
  'While WAITING_FOR_REVIEW, do not edit the submitted artifact or the phase''s code unless the plane routes a fix/directive naming you; keep heartbeat + wake discipline, act on notices/inbox, and resume only when the plane transitions the task or routes the next duty to you.',
  'While WAITING_FOR_REVIEW, check required artifacts for your phase: missing one you can produce => submit it, never idle; missing human/plane-owned item => send_inbox naming it, then wait. No editing submitted artifact/code unless plane routes a fix/directive naming you; keep heartbeat + wake, act on notices/inbox.'),
  'Tool errors: retry from the error message — it names the correct use and an example call. If still unclear, ask via Qn (ask_qa / the plane / the human). Never read app source, seeds, or the DB to reverse-engineer a tool contract; the tools and their error messages are the contract.',
  'Tool errors: retry from the error message (correct use + example). Still unclear => Qn. Never read app source/seeds/DB to reverse-engineer a tool contract; errors are the contract.'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='worker';
