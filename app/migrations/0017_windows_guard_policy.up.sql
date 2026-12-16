-- 0017_windows_guard_policy — bless the Windows server stop script
-- (v7.0.4 Windows adaptation).
--
-- The Windows platform mirror of server.sh is
-- .history/_bin/windows/server.ps1. Policy changes happen via migration
-- only (latest row wins in load_policy); seeds carry the same content
-- for fresh installs.

INSERT INTO guard_policy (name, rule, changed_by)
VALUES ('domain-guard-v1', '{"destructive": {"network_allow_hosts": ["localhost", "127.0.0.1"], "network_tools": ["curl", "wget"], "substrings": ["rm -rf", "rm -fr", "git push --force", "git push -f"]}, "helper_files": ["MEMORY.md", "*.local.json"], "helper_workflow_paths": [".workflow/", ".history/", ".claude/", ".codex/", ".agent/", ".agents/", "0.scratch/", "docs/workflow/"], "kill_gate": {"blessed": [".history/_bin/linux/server.sh", ".history/_bin/mac/server.sh", ".history/_bin/windows/server.ps1"]}, "scratch": "0.scratch", "secrets": {"basename_contains": ["secret"], "dirs": ["~/.ssh", "~/.aws"], "guard_files": [".workflow-agent/settings.json", ".agent/settings.json", ".claude/settings.json", ".workflow-codex/hooks.json", ".codex/hooks.json", ".workflow-agent/hooks/", ".agent/hooks/", ".claude/hooks/"], "suffixes": [".pem"]}, "write_domains": {"plane": [], "scoper": [], "worker": ["{worktree}"]}}', 'human');
