"""2026-12-24 helper-report fixes: inline-only document artifacts,
guard artifact-file deny, delegation edge fix-handling->adjudication,
release_claim release/re-token, fix-routing routed_to liveness,
spawn named-worker warning, plane batch-tick template, migration 0037.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.guard import guard_check
from workflow_app.human import fill_decision
from workflow_app.plane import create_task, release_claim, spawn, transition
from workflow_app.roles import declare_role
from workflow_app.worker import claim, submit_artifact

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT = "test-inline-project"
PREFIX = "test-inline-"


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
def engine():
    eng = connect(load_config().db_dsn)
    eng.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING", (PROJECT, PROJECT))
    yield eng
    for table in ("inbox", "notices", "worklog", "decisions", "claims",
                  "artifacts", "reviews"):
        eng.execute(f"DELETE FROM {table} WHERE task_id LIKE '{PREFIX}%'")
    eng.execute(f"DELETE FROM agents WHERE task_id LIKE '{PREFIX}%'")
    eng.execute("DELETE FROM agents WHERE agent_id LIKE 'claude:997%'")
    eng.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'")
    eng.close()


def _task(engine, task_id, form="snippet-review", phase="fix-handling"):
    create_task(engine, form, f"test {task_id}", PROJECT, task_id=task_id)
    engine.execute(
        "UPDATE tasks SET phase = %s, status = 'IN_REVIEW' WHERE task_id = %s",
        (phase, task_id))
    return task_id


def _agent(engine, role, pid, task_id=None, project_id=None):
    return declare_role(engine, role, pid=pid, harness="claude",
                        task_id=task_id, project_id=project_id)["agent_id"]


@requires_db
def test_document_artifact_inline_only_commit_list_unchanged(engine):
    task_id = _task(engine, PREFIX + "inline", form="feature", phase="impl")
    worker = _agent(engine, "worker", 997001, task_id)
    assert claim(engine, task_id, "impl", ["src/"], "impl",
                 agent_id=worker)["granted"]
    for ref in ("plan.md", ".worktree/x/plan.md", "/tmp/plan.md", "one line"):
        with pytest.raises(ValueError, match="inline only.*legal route|inline only"):
            submit_artifact(engine, task_id, "report-impl.md",
                            content_ref=ref, agent_id=worker)
    row = submit_artifact(engine, task_id, "report-impl.md",
                          content_ref="# report\nbody", agent_id=worker)
    assert row["content_ref"] == "# report\nbody"
    commits = submit_artifact(engine, task_id, "impl-commits",
                              content_ref='["abc123"]', agent_id=worker)
    assert json.loads(commits["content_ref"]) == ["abc123"]


@requires_db
def test_guard_denies_artifact_md_in_worktree(engine, tmp_path):
    root = str(tmp_path)
    slug = PREFIX + "guard"
    wt = os.path.join(root, ".worktree", slug)
    os.makedirs(os.path.join(wt, "src"), exist_ok=True)
    for path in ("plan.md", "docs/brief-impl.md", "review-notes.md"):
        v = guard_check(engine, "Write", path=os.path.join(wt, path),
                        cwd=root, project_root=root, role="worker", slug=slug)
        assert not v["allowed"] and v["rule"] == "rule-4b", (path, v)
        assert "submit_artifact" in v["reason"]
    # src/test docs and code are not artifact-shaped.
    for path in ("src/plan.md", "src/Foo.java", "README.md"):
        v = guard_check(engine, "Write", path=os.path.join(wt, path),
                        cwd=root, project_root=root, role="worker", slug=slug)
        assert v["allowed"], (path, v)
    # Bash heredoc to artifact file denied too.
    v = guard_check(engine, "Bash",
                    command=f"cat > {wt}/plan.md <<'EOF'\nx\nEOF",
                    cwd=root, project_root=root, role="worker", slug=slug)
    assert not v["allowed"] and v["rule"] == "rule-4b"


@requires_db
def test_delegation_edge_and_backward_refusal_route(engine):
    task_id = _task(engine, PREFIX + "deleg")
    plane = _agent(engine, "plane", 997002, project_id=PROJECT)
    with pytest.raises(ValueError, match="delegation order"):
        transition(engine, task_id, "adjudication", agent_id=plane)
    moved = transition(engine, task_id, "adjudication",
                       evidence="human: you can do the fix for me",
                       agent_id=plane)
    assert moved["phase"] == "adjudication"
    with pytest.raises(ValueError, match="legal routes.*delegation edge"):
        transition(engine, task_id, "review-pass-1", agent_id=plane)


@requires_db
def test_release_claim_release_and_retoken(engine):
    task_id = _task(engine, PREFIX + "release")
    worker = _agent(engine, "worker", 997003, task_id)
    other = _agent(engine, "worker", 997004, task_id)
    plane = _agent(engine, "plane", 997005, project_id=PROJECT)
    first = claim(engine, task_id, "fix-handling", [], "review only",
                  agent_id=worker)
    assert first["granted"]
    denied = claim(engine, task_id, "fix-handling", ["src/"], "fix",
                   agent_id=other)
    assert not denied["granted"] and "release_claim" in denied["reason"]
    # Re-token in place: worktree domain without releasing.
    retok = release_claim(engine, first["claim_id"],
                          resource_tokens=["src/feature/"],
                          reason="delegated fix", agent_id=plane)
    assert retok["retokened"] and retok["status"] == "DECLARED"
    assert retok["resource_tokens"] == ["src/feature/"]
    # Release: fresh claim then succeeds.
    rel = release_claim(engine, first["claim_id"], agent_id=plane)
    assert rel["released"] and rel["status"] == "RELEASED"
    assert claim(engine, task_id, "fix-handling", ["src/"], "fix",
                 agent_id=other)["granted"]
    with pytest.raises(ValueError, match="not holding"):
        release_claim(engine, first["claim_id"], agent_id=plane)
    notices = engine.fetchall(
        "SELECT body FROM notices WHERE task_id = %s "
        "AND notice_type = 'claim_change'", (task_id,))
    events = {json.loads(n["body"])["event"] for n in notices}
    assert {"token_change", "release"} <= events


@requires_db
def test_fix_routing_dead_worker_refused_live_ok(engine):
    task_id = _task(engine, PREFIX + "routing", form="feature", phase="fix")
    live = _agent(engine, "worker", 997006, task_id)
    dead = _agent(engine, "worker", 997007, task_id)
    engine.execute(
        "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
        (now_epoch() - 7200, dead))
    with pytest.raises(ValueError, match="no fresh heartbeat.*Legal"):
        fill_decision(engine, task_id, "fix-routing", "routed",
                      release=True, routed_to=dead)
    with pytest.raises(ValueError, match="no fresh heartbeat"):
        fill_decision(engine, task_id, "fix-routing", "routed",
                      release=True, routed_to="claude:997999")
    ok = fill_decision(engine, task_id, "fix-routing", "routed",
                       release=True, routed_to=live)
    assert ok["status"] == "RELEASED"


@requires_db
def test_spawn_named_dead_worker_warns(engine):
    task_id = _task(engine, PREFIX + "spawnwarn", form="feature", phase="fix")
    plane = _agent(engine, "plane", 997008, project_id=PROJECT)
    result = spawn(engine, "worker", task_id, "fix", agent_id=plane,
                   worker_id="claude:997998")
    assert result["spawned"] and "no fresh heartbeat" in result["warning"]


def test_templates_batch_tick_and_inline():
    seeds = json.loads((APP_DIR / "seeds/agent_roles.json").read_text())
    by_name = {r["name"]: r["template"] for r in seeds["agent_roles"]}
    assert "Batch tick" in by_name["plane"]
    assert "group by task" in by_name["plane"]
    assert "delegate verification to your review-subagent" in by_name["plane"]
    assert "release_claim" in by_name["plane"]
    assert "Artifacts inline only" in by_name["worker"]
    up = (APP_DIR / "migrations"
          / "0037_inline_artifacts_delegation_batch_templates.up.sql").read_text()
    down = (APP_DIR / "migrations"
            / "0037_inline_artifacts_delegation_batch_templates.down.sql").read_text()
    assert "Batch tick" in up and "Artifacts inline only" in up
    assert "Batch tick" in down


@requires_db
def test_migration_0037_idempotent(engine):
    up = (APP_DIR / "migrations"
          / "0037_inline_artifacts_delegation_batch_templates.up.sql").read_text()
    down = (APP_DIR / "migrations"
            / "0037_inline_artifacts_delegation_batch_templates.down.sql").read_text()
    original = {r["name"]: r["template"] for r in engine.fetchall(
        "SELECT name, template FROM agent_roles")}
    assert "reviewer" not in original
    try:
        # On the current (review-subagent-worded) seed text, down/up are
        # guarded no-ops and must not duplicate the paragraphs.
        engine.execute(down)
        engine.execute(up)
        engine.execute(up)
        current = {r["name"]: r["template"] for r in engine.fetchall(
            "SELECT name, template FROM agent_roles")}
        assert current["plane"].count("Batch tick") == 1
        assert current["worker"].count("Artifacts inline only") == 1
        # Against a pre-0037 baseline the migration appends exactly its
        # paragraphs, idempotently, and down removes exactly them.
        engine.execute("UPDATE agent_roles SET template = 'plane baseline' "
                       "WHERE name = 'plane'")
        engine.execute("UPDATE agent_roles SET template = 'worker baseline' "
                       "WHERE name = 'worker'")
        engine.execute(up)
        after = {r["name"]: r["template"] for r in engine.fetchall(
            "SELECT name, template FROM agent_roles")}
        assert after["plane"].startswith("plane baseline")
        assert "Batch tick" in after["plane"]
        assert after["worker"].startswith("worker baseline")
        assert "Artifacts inline only" in after["worker"]
        engine.execute(up)
        assert {r["name"]: r["template"] for r in engine.fetchall(
            "SELECT name, template FROM agent_roles")} == after
        engine.execute(down)
        rolled = {r["name"]: r["template"] for r in engine.fetchall(
            "SELECT name, template FROM agent_roles")}
        assert rolled["plane"] == "plane baseline"
        assert rolled["worker"] == "worker baseline"
        engine.execute(down)
        assert {r["name"]: r["template"] for r in engine.fetchall(
            "SELECT name, template FROM agent_roles")} == rolled
    finally:
        for name, template in original.items():
            engine.execute(
                "UPDATE agent_roles SET template = %s WHERE name = %s",
                (template, name))
