-- 0016_helper_binding — human-declarable helper (v7.0.4 fix).
--
-- Helper is human-declarable only (user ruling 2026-12-16): an agent
-- cannot declare/register itself as helper; the human binds a session
-- pid from the board or the CLI. The binding is the agents row:
-- bound_by='human' + process_start_time (pid-reuse check), exempt from
-- heartbeat freshness — liveness is the process itself. Existing helper
-- rows predate the binding mechanism (self-declared, not human grants)
-- and are removed; the human re-binds properly.
--
-- Helper write domain becomes a denylist (everything except project
-- files; workflow files incl. settings/hooks allowed): new guard-policy
-- row (latest row wins in load_policy; policy changes via migration
-- only) + helper template rewrite. Seeds carry the same content for
-- fresh installs. No SQL time function: changed_at stays NULL on the
-- migration-inserted policy row.

ALTER TABLE agents ADD COLUMN IF NOT EXISTS bound_by varchar;
ALTER TABLE agents ADD COLUMN IF NOT EXISTS process_start_time bigint;

DELETE FROM agents WHERE role = 'helper';

INSERT INTO guard_policy (name, rule, changed_by)
VALUES ('domain-guard-v1', '{"destructive": {"network_allow_hosts": ["localhost", "127.0.0.1"], "network_tools": ["curl", "wget"], "substrings": ["rm -rf", "rm -fr", "git push --force", "git push -f"]}, "helper_files": ["MEMORY.md", "*.local.json"], "helper_workflow_paths": [".workflow/", ".history/", ".claude/", ".codex/", ".agent/", ".agents/", "0.scratch/", "docs/workflow/"], "kill_gate": {"blessed": [".history/_bin/linux/server.sh", ".history/_bin/mac/server.sh"]}, "scratch": "0.scratch", "secrets": {"basename_contains": ["secret"], "dirs": ["~/.ssh", "~/.aws"], "guard_files": [".workflow-agent/settings.json", ".agent/settings.json", ".claude/settings.json", ".workflow-codex/hooks.json", ".codex/hooks.json", ".workflow-agent/hooks/", ".agent/hooks/", ".claude/hooks/"], "suffixes": [".pem"]}, "write_domains": {"plane": [], "scoper": [], "worker": ["{worktree}"]}}', 'human');

UPDATE agent_roles
SET template = 'Your role — helper. You do adoption, migration, and repair work the human asks for. You are human-declarable only: the human bound your session pid as helper from the board or the CLI; you cannot declare or register yourself as helper, and while bound you cannot declare any other role until the human unbinds you.

You never write project files, never write plan or task evidence, and never decide transitions, gates, or spawning. Those belong to the plane, the workers, and the human.

Your write domain is a denylist: everything except project files. Workflow files are yours to touch — .workflow/, .history/, .claude/ (settings and hooks included), .codex/, .agent/, .agents/, 0.scratch/, docs/workflow/, MEMORY.md, *.local.json. Anything else in the repo is a project file and the domain guard denies it.

Migration rule: never blind-copy. Refresh to staging, diff, port adaptations, run init repair, re-verify. A package defect is fixed in the package, not by adapting locally — record it in the defect ledger instead.

Domain guard: no secrets paths; no rm -rf, force-push, or curl except localhost; no raw kill; no stopping servers.

If the app is down: you go idle like every other agent. No workflow work without the app.',
    workflow_version = '7.0.4',
    updated_by = 'system'
WHERE name = 'helper';
