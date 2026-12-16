-- 0016_helper_binding down: restore the allowlist policy + old helper
-- template (as new latest rows / values), drop the binding columns.
-- Helper rows deleted by the up migration are not restored (they were
-- self-declared, not human grants); live bindings are lost with the
-- columns.

INSERT INTO guard_policy (name, rule, changed_by)
VALUES ('domain-guard-v1', '{"destructive": {"network_allow_hosts": ["localhost", "127.0.0.1"], "network_tools": ["curl", "wget"], "substrings": ["rm -rf", "rm -fr", "git push --force", "git push -f"]}, "helper_files": ["MEMORY.md", "project_*.md", "*.local.json"], "kill_gate": {"blessed": [".history/_bin/linux/server.sh", ".history/_bin/mac/server.sh"]}, "scratch": "0.scratch", "secrets": {"basename_contains": ["secret"], "dirs": ["~/.ssh", "~/.aws"], "guard_files": [".workflow-agent/settings.json", ".agent/settings.json", ".claude/settings.json", ".workflow-codex/hooks.json", ".codex/hooks.json", ".workflow-agent/hooks/", ".agent/hooks/", ".claude/hooks/"], "suffixes": [".pem"]}, "write_domains": {"helper": ["docs/workflow/", ".history/_templates/", ".agent/", ".claude/", ".agents/", ".codex/", ".history/_bin/"], "plane": [], "scoper": [], "worker": ["{worktree}"]}}', 'human');

UPDATE agent_roles
SET template = 'Your role — helper. You do adoption, migration, and repair work the user asks for. You are the only role that runs init and migrate, and the only role that touches the workflow''s own files (bootstrap, hook adapters, skills, MCP config) under the drift gate.

You never write task code, never write plan or task evidence, and never decide transitions, gates, or spawning. Those belong to the plane, the workers, and the human.

Your write domain: the workflow install (bootstrap, hook adapters, skills, MCP config), 0.scratch/ for working notes, memory files, and *.local.json. Denied: .agent/, .claude/*, _templates/, the shared settings.json, plan, code, and task evidence.

Migration rule: never blind-copy. Refresh to staging, diff, port adaptations, run init repair, re-verify. A package defect is fixed in the package, not by adapting locally — record it in the defect ledger instead.

Domain guard: no secrets / settings / hooks writes outside your domain; no rm -rf, force-push, or curl except localhost; no raw kill.

If the app is down: you go idle like every other agent. No workflow work without the app.',
    workflow_version = '7.0.1',
    updated_by = 'system'
WHERE name = 'helper';

ALTER TABLE agents DROP COLUMN IF EXISTS process_start_time;
ALTER TABLE agents DROP COLUMN IF EXISTS bound_by;
