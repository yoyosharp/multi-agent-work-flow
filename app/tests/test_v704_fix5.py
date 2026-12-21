"""v7.0.4 fix round 5 tests: Codex hook output schema, token collector
+ panel, Summary redesign, pre-v7 leftover instruction/warning.

Needs a live Postgres for DB tests; skipped when unreachable.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from workflow_app.board import _summary_csv, _summary_data, _summary_html
from workflow_app.bootstrap import detect_pre_v7_leftovers, leftover_warning
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.tokens import collect_tokens, parse_claude_transcript

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT = "test-fix5-project"
NODE = "test-fix5-node"

requires_posix = pytest.mark.skipif(
    os.name == "nt", reason="POSIX shell hook; Windows uses the PowerShell hook"
)


def _db_available() -> bool:
    try:
        engine = connect(load_config().db_dsn)
        try:
            return bool(engine.health().get("ok"))
        finally:
            engine.close()
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db_available(), reason="no local Postgres")


@pytest.fixture()
def engine(tmp_path):
    eng = connect(load_config().db_dsn)
    eng.execute(
        "INSERT INTO nodes (node_id) VALUES (%s) ON CONFLICT DO NOTHING", (NODE,))
    eng.execute(
        """INSERT INTO projects (project_id, name) VALUES (%s, %s)
           ON CONFLICT (project_id) DO NOTHING""", (PROJECT, PROJECT))
    eng.execute(
        """INSERT INTO project_locations (project_id, node_id, repo, harness)
           VALUES (%s, %s, %s, 'claude')
           ON CONFLICT (project_id, node_id) DO UPDATE SET repo = EXCLUDED.repo""",
        (PROJECT, NODE, str(tmp_path / "repo")))
    yield eng
    eng.execute("DELETE FROM token_usage WHERE node_id = %s", (NODE,))
    eng.execute("DELETE FROM token_ingest_state WHERE node_id = %s", (NODE,))
    eng.execute("DELETE FROM project_locations WHERE node_id = %s", (NODE,))
    eng.close()


# --- 1. Codex hook schema -------------------------------------------------

def _run_codex_hook(tmp_path, guard_rc: int):
    fake_app = tmp_path / "workflow-app"
    fake_app.write_text(
        "#!/bin/sh\n"
        + ('echo \'{"allowed": true}\'; exit 0\n' if guard_rc == 0
           else 'echo \'{"allowed": false, "reason": "rule-3: plane may write only under 0.scratch/"}\'; exit 2\n'))
    fake_app.chmod(0o755)
    script = (APP_DIR / "bootstrap/hooks/domain-guard-codex.sh").read_text()
    script = script.replace("{{APP_COMMAND}}", str(fake_app))
    hook = tmp_path / "domain-guard.sh"
    hook.write_text(script)
    payload = json.dumps({
        "tool_name": "Write",
        "tool_input": {"file_path": ".history/TASK_LIST.md"},
        "cwd": str(tmp_path),
    })
    return subprocess.run(["bash", str(hook)], input=payload,
                          capture_output=True, text=True, timeout=30)


@requires_posix
def test_codex_hook_allow_uses_hook_specific_output(tmp_path):
    result = _run_codex_hook(tmp_path, guard_rc=0)
    assert result.returncode == 0
    body = json.loads(result.stdout)
    specific = body["hookSpecificOutput"]
    assert specific["hookEventName"] == "PreToolUse"
    assert specific["permissionDecision"] == "allow"
    assert "decision" not in body


@requires_posix
def test_codex_hook_deny_uses_hook_specific_output(tmp_path):
    result = _run_codex_hook(tmp_path, guard_rc=2)
    assert result.returncode == 0
    body = json.loads(result.stdout)
    specific = body["hookSpecificOutput"]
    assert specific["hookEventName"] == "PreToolUse"
    assert specific["permissionDecision"] == "deny"
    assert "rule-3" in specific["permissionDecisionReason"]
    assert "decision" not in body


# --- 2. Token collector ---------------------------------------------------

def _transcript(tmp_path: Path, repo: Path) -> Path:
    root = tmp_path / "claude-projects" / "encoded"
    root.mkdir(parents=True)
    lines = [
        {"type": "assistant", "sessionId": "sess-1", "cwd": str(repo),
         "timestamp": "2026-12-17T10:00:00Z",
         "message": {"id": "msg-1", "usage": {
             "input_tokens": 100, "cache_read_input_tokens": 900,
             "cache_creation_input_tokens": 50, "output_tokens": 20}}},
        # duplicate message id: must be deduped
        {"type": "assistant", "sessionId": "sess-1", "cwd": str(repo),
         "timestamp": "2026-12-17T10:00:01Z",
         "message": {"id": "msg-1", "usage": {
             "input_tokens": 100, "cache_read_input_tokens": 900,
             "cache_creation_input_tokens": 50, "output_tokens": 20}}},
        {"type": "assistant", "sessionId": "sess-1", "cwd": str(repo / "sub"),
         "timestamp": "2026-12-17T11:00:00Z",
         "message": {"id": "msg-2", "usage": {
             "input_tokens": 200, "cache_read_input_tokens": 0,
             "cache_creation_input_tokens": 0, "output_tokens": 30}}},
        {"type": "user", "sessionId": "sess-1", "cwd": str(repo)},
    ]
    path = root / "sess-1.jsonl"
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    return path


def test_parse_transcript_dedupes_by_message_id(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    path = _transcript(tmp_path, repo)
    aggregates = parse_claude_transcript(path)
    assert len(aggregates) == 1
    bucket = next(iter(aggregates.values()))
    assert bucket["calls"] == 2
    assert bucket["fresh"] == 300
    assert bucket["cache_read"] == 900
    assert bucket["output_tokens"] == 50


@requires_db
def test_collect_tokens_idempotent_and_project_mapped(engine, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _transcript(tmp_path, repo)
    root = tmp_path / "claude-projects"
    first = collect_tokens(engine, NODE, claude_dir=root)
    assert first["files_ingested"] == 1
    assert first["rows_upserted"] == 1
    row = engine.fetchone(
        "SELECT * FROM token_usage WHERE node_id = %s", (NODE,))
    assert row["project_id"] == PROJECT
    assert row["fresh"] == 300 and row["calls"] == 2
    # Re-ingest unchanged: watermark skips; totals unchanged.
    second = collect_tokens(engine, NODE, claude_dir=root)
    assert second["files_skipped"] == 1
    assert second["files_ingested"] == 0
    # Changed file: aggregate replaced, not doubled.
    path = root / "encoded" / "sess-1.jsonl"
    with path.open("a") as handle:
        handle.write(json.dumps({
            "type": "assistant", "sessionId": "sess-1", "cwd": str(repo),
            "timestamp": "2026-12-17T12:00:00Z",
            "message": {"id": "msg-3", "usage": {
                "input_tokens": 50, "cache_read_input_tokens": 0,
                "cache_creation_input_tokens": 0, "output_tokens": 5}}}) + "\n")
    os.utime(path, (now_epoch() + 10, now_epoch() + 10))
    third = collect_tokens(engine, NODE, claude_dir=root)
    assert third["files_ingested"] == 1
    row = engine.fetchone(
        "SELECT * FROM token_usage WHERE node_id = %s", (NODE,))
    assert row["fresh"] == 350 and row["calls"] == 3


@requires_db
def test_collect_tokens_byte_cap_defers(engine, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _transcript(tmp_path, repo)
    root = tmp_path / "claude-projects"
    other = root / "encoded" / "sess-2.jsonl"
    other.write_text(json.dumps({
        "type": "assistant", "sessionId": "sess-2", "cwd": "/elsewhere",
        "timestamp": "2026-12-17T10:00:00Z",
        "message": {"id": "msg-9", "usage": {"input_tokens": 10,
                                             "output_tokens": 1}}}) + "\n")
    report = collect_tokens(engine, NODE, claude_dir=root, byte_cap=1)
    assert report["files_ingested"] == 1
    assert report["files_deferred"] == 1


# --- 3. Summary -----------------------------------------------------------

@requires_db
def test_summary_html_and_csv(engine, tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _transcript(tmp_path, repo)
    collect_tokens(engine, NODE, claude_dir=tmp_path / "claude-projects")
    html_out = _summary_html(engine, {"range": ["30"]})
    for marker in ("kpi-strip", "Total tasks", "Delivered", "ON_STALE",
                   "Pending gates", "Living workers", "Fresh tokens today",
                   "Status distribution", "Weekly trend", "Token usage",
                   "Project health", "Export CSV", "seg-on"):
        assert marker in html_out, marker
    data = _summary_data(engine, 30)
    assert data["token_days"], "token panel aggregates present"
    csv_out = _summary_csv(engine, {"range": ["30"]})
    assert csv_out.startswith("section,key,value")
    assert "kpi,total_tasks," in csv_out


# --- 4. Leftovers ---------------------------------------------------------

def test_detect_pre_v7_leftovers(tmp_path):
    (tmp_path / ".claude" / "skills" / "worker").mkdir(parents=True)
    (tmp_path / ".claude" / "commands").mkdir(parents=True)
    (tmp_path / ".claude" / "commands" / "control-plane.md").write_text("v7")
    (tmp_path / ".claude" / "commands" / "requirements-grill.md").write_text("v6")
    (tmp_path / ".agents" / "skills" / "worker").mkdir(parents=True)
    (tmp_path / ".agents" / "skills" / "worker" / "SKILL.md").write_text("v7")
    (tmp_path / ".agents" / "skills" / "workflow-init").mkdir(parents=True)
    (tmp_path / ".agents" / "skills" / "workflow-init" / "SKILL.md").write_text("v6")
    (tmp_path / ".claude" / "plane.lock").write_text("host:1")
    (tmp_path / ".claude" / "settings.json.bak").write_text("{}")
    (tmp_path / "docs" / "workflow").mkdir(parents=True)
    (tmp_path / ".history" / "_bin" / "windows").mkdir(parents=True)
    (tmp_path / ".workflow" / ".git").mkdir(parents=True)
    (tmp_path / "AGENTS.md").write_text("read docs/workflow/anchors.md")
    found = detect_pre_v7_leftovers(tmp_path)
    joined = "\n".join(found)
    for marker in (".claude/skills", ".claude/commands/ extras",
                   ".agents/skills/ extras", "requirements-grill.md", "plane.lock",
                   "settings.json.bak", "docs/workflow", "_bin/windows",
                   ".workflow/", "AGENTS.md"):
        assert marker in joined, marker
    warning = leftover_warning(tmp_path)
    assert warning and ".v6-attic" in warning


def test_detect_leftovers_clean_repo(tmp_path):
    (tmp_path / ".claude" / "commands").mkdir(parents=True)
    (tmp_path / ".claude" / "commands" / "worker.md").write_text("v7")
    (tmp_path / ".agents" / "skills" / "worker").mkdir(parents=True)
    (tmp_path / ".agents" / "skills" / "worker" / "SKILL.md").write_text("v7")
    (tmp_path / ".agents" / "skills" / "shutdown").mkdir(parents=True)
    (tmp_path / ".agents" / "skills" / "shutdown" / "SKILL.md").write_text("v7")
    assert detect_pre_v7_leftovers(tmp_path) == []
    assert leftover_warning(tmp_path) is None


def test_leftover_instruction_present():
    text = (APP_DIR / "bootstrap/normalization-instruction.md").read_text()
    assert "Pre-v7 leftovers" in text
    assert ".v6-attic" in text
    assert ".agents/skills" in text
    readme = (APP_DIR / "README.md").read_text()
    assert "Remove the pre-v7 leftovers" in readme
