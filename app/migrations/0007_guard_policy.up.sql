-- 0007_guard_policy up: seed the guard-policy row (domain-guard-v1).
-- The policy DATA lives in guard_policy (changed via migration only,
-- human, Layer 4 Q2); the RULES are hardcoded in workflow_app/guard.py.
-- The same content lives in seeds/guard_policy.json (the seed loader
-- inserts it idempotently); a test asserts the two agree. The INSERT is
-- skipped when a row with this name exists, so a live-tuned policy is
-- never overwritten by a re-migrate.

INSERT INTO guard_policy (name, rule, changed_by)
SELECT 'domain-guard-v1',
       '{"destructive": {"network_allow_hosts": ["localhost", "127.0.0.1"], "network_tools": ["curl", "wget"], "substrings": ["rm -rf", "rm -fr", "git push --force", "git push -f"]}, "helper_files": ["MEMORY.md", "project_*.md", "*.local.json"], "kill_gate": {"blessed": [".history/_bin/linux/server.sh", ".history/_bin/mac/server.sh"]}, "scratch": "0.scratch", "secrets": {"basename_contains": ["secret"], "dirs": ["~/.ssh", "~/.aws"], "guard_files": [".workflow-agent/settings.json", ".agent/settings.json", ".claude/settings.json", ".workflow-codex/hooks.json", ".codex/hooks.json", ".workflow-agent/hooks/", ".agent/hooks/", ".claude/hooks/"], "suffixes": [".pem"]}, "write_domains": {"helper": ["docs/workflow/", ".history/_templates/", ".agent/", ".claude/", ".agents/", ".codex/", ".history/_bin/"], "plane": [], "scoper": [], "worker": ["{worktree}"]}}'::jsonb,
       'human'
WHERE NOT EXISTS (SELECT 1 FROM guard_policy WHERE name = 'domain-guard-v1');
