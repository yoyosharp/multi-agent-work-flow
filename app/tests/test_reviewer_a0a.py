"""A0+A tests (2026-12-23): reviewer role, Fn/A-slot author/filled_by,
spawn fail-fast/backoff/dead-letter/cancel, ladder-ascent templates,
guard Bash heredoc/redirect gating, task-scoped reads.

Needs a live Postgres (scratch DB); skipped when unreachable.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_app.adapters import (
    Adapter,
    SpawnResult,
    build_worker_prompt,
    check_spawn_exec,
    consume_spawn_notices,
    spawn_backoff_seconds,
)
from workflow_app.assembly import ROLE_TOOL_NAMES
from workflow_app.board import _submit_slots
from workflow_app.codex_wake import WAKE_ROLES
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.decisiveness import ledger_rows, resolve_slot
from workflow_app.guard import _bash_write_targets, guard_check
from workflow_app.health import status
from workflow_app.pause import PAUSABLE_ROLES
from workflow_app.plane import create_task, request_review, spawn as spawn_tool
from workflow_app.roles import AGENT_DECLARABLE_ROLES, ROLES, RoleError, declare_role
from workflow_app.tools import get_inbox, get_notices
from workflow_app.worker import ask_qa, claim, record_review

APP_DIR = Path(__file__).resolve().parents[1]
PROJECT = "test-a0a-project"
PREFIX = "test-a0a-"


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
    for table in ("slot_resolutions", "slot_attempts", "qa", "inbox",
                  "notices", "worklog", "decisions", "claims", "artifacts",
                  "reviews"):
        eng.execute(f"DELETE FROM {table} WHERE task_id LIKE '{PREFIX}%'")
    eng.execute("DELETE FROM notices WHERE notice_type IN "
                "('spawn_unavailable', 'spawn_dead_letter', 'a0a-scope') "
                "AND task_id IS NULL")
    eng.execute("DELETE FROM inbox WHERE message_type = 'a0a-scope' "
                "AND task_id IS NULL")
    eng.execute(f"DELETE FROM agents WHERE task_id LIKE '{PREFIX}%'")
    eng.execute("DELETE FROM agents WHERE agent_id LIKE 'claude:997%'")
    eng.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'")
    eng.close()


def _task(engine, task_id: str, phase: str = "impl") -> str:
    create_task(engine, "feature", f"test {task_id}", PROJECT, task_id=task_id)
    engine.execute("UPDATE tasks SET phase = %s, status = 'IN_PROGRESS' "
                   "WHERE task_id = %s", (phase, task_id))
    return task_id


def _agent(engine, role: str, pid: int, task_id: str | None = None,
           project_id: str | None = None) -> str:
    row = declare_role(engine, role, pid=pid, harness="claude",
                       task_id=task_id, project_id=project_id)
    return row["agent_id"]


# --- role surface (no DB) ---------------------------------------------------

def test_reviewer_role_surface() -> None:
    assert "reviewer" not in ROLES
    assert "reviewer" not in AGENT_DECLARABLE_ROLES

def test_templates_ladder_ascent_and_review_subagent() -> None:
    seeds = json.loads((APP_DIR / "seeds/agent_roles.json").read_text())
    templates = {r["name"]: r["template"] for r in seeds["agent_roles"]}
    for role in ("plane", "worker"):
        assert "Ladder ascent (mechanical" in templates[role], role
        assert "IDLE every 30 minutes (NOT hourly)" in templates[role], role
        assert "state-mutating tool call" in templates[role], role
    # No reviewer template: the plane template carries the
    # review-subagent seat (never claims, plane records the verdict).
    assert "reviewer" not in templates
    assert "Review-subagent (no reviewer role)" in templates["plane"]
    assert "does not declare_role, claim, spawn as a workflow agent" \
        in templates["plane"]
    assert "record_review is plane-called" in templates["plane"]
    assert "record_review" not in ROLE_TOOL_NAMES["worker"]
    assert "What you may call:" not in templates["worker"]


def test_reviewer_prompt_has_no_claim() -> None:
    with pytest.raises(Exception, match="review"):
        build_worker_prompt("reviewer", "t1", "code-review", "feature", 2, review_id=42)

def test_bash_write_target_parsing() -> None:
    assert _bash_write_targets("cat > src/x.py <<EOF\nhi > nope\nEOF") == ["src/x.py"]
    assert _bash_write_targets("echo hi >> 0.scratch/a.md") == ["0.scratch/a.md"]
    assert _bash_write_targets("cmd 2>/dev/null 2>&1") == []
    assert _bash_write_targets("cat <<EOF | tee src/y.py\nhi\nEOF") == ["src/y.py"]
    assert _bash_write_targets("sed -i s/a/b/ src/x.py") == ["src/x.py"]
    assert spawn_backoff_seconds(1) == 30
    assert spawn_backoff_seconds(2) == 60
    assert spawn_backoff_seconds(99) == 900


# --- review-subagent dispatch / record (no reviewer role) ------------------

@requires_db
def test_review_subagent_dispatch_skips_no_fix_worker(engine) -> None:
    task_id = _task(engine, PREFIX + "spawn")
    plane = _agent(engine, "plane", 997001, project_id=PROJECT)
    worker = _agent(engine, "worker", 997002, task_id)
    granted = claim(engine, task_id, "impl", ["src/"], "impl work",
                    agent_id=worker)
    assert granted["granted"]
    # Worker spawn still blocked by the live worker (no-fix-worker).
    with pytest.raises(RoleError, match="no-fix-worker"):
        spawn_tool(engine, "worker", task_id, "impl", agent_id=plane)
    # There is no reviewer to spawn: refused by name, naming the
    # review-subagent route (request_review + plane record_review).
    with pytest.raises(RoleError, match="unknown role: 'reviewer'"):
        spawn_tool(engine, "reviewer", task_id, "code-review", agent_id=plane)
    # Feature v2: request_review needs the diff anchor.
    with pytest.raises(ValueError, match="anchor"):
        request_review(engine, task_id, "code-review", agent_id=plane)
    slot = request_review(engine, task_id, "code-review", agent_id=plane,
                          base_commit="aaa111", head_commit="bbb222",
                          step_id="feature-v2-07-code-review")
    assert slot["actor"] == "review-subagent"
    notice = engine.fetchone(
        """SELECT recipient_role, body FROM notices
           WHERE task_id = %s AND notice_type = 'review_subagent_assignment'""",
        (task_id,))
    assert notice["recipient_role"] == "plane"
    assert json.loads(notice["body"])["review_id"] == slot["review_id"]
    # No spawn notice is ever addressed to a reviewer seat.
    assert engine.fetchone(
        """SELECT 1 AS ok FROM notices WHERE task_id = %s
           AND notice_type = 'spawn' AND recipient_role = 'reviewer'""",
        (task_id,)) is None
    # The verdict lands while the impl worker is live + holding: the
    # plane records its review-subagent's verdict, with run provenance.
    with pytest.raises(ValueError, match="run_id"):
        record_review(engine, slot["review_id"], "PASS", [], agent_id=plane)
    row = record_review(engine, slot["review_id"], "PASS", [],
                        agent_id=plane, run_id="a0a-spawn-run")
    assert row["verdict"] == "PASS" and row["filled_by"] == plane


@requires_db
def test_human_reviewer_spawn_refused_no_slot(engine) -> None:
    task_id = _task(engine, PREFIX + "humanspawn")
    # Even a human spawn cannot create a reviewer seat/slot any more.
    with pytest.raises(RoleError, match="unknown role: 'reviewer'"):
        spawn_tool(engine, "reviewer", task_id, "code-review",
                   human_spawn=True)
    assert engine.fetchone(
        "SELECT count(*) AS n FROM reviews WHERE task_id = %s",
        (task_id,))["n"] == 0
    # The slot route is request_review (plane), anchored on form v2.
    slot = request_review(engine, task_id, "code-review",
                          base_commit="aaa111", head_commit="bbb222")
    row = engine.fetchone(
        "SELECT author, verdict, base_commit, head_commit FROM reviews "
        "WHERE review_id = %s", (slot["review_id"],))
    assert row["author"] == "plane" and row["verdict"] is None
    assert row["base_commit"] == "aaa111" and row["head_commit"] == "bbb222"


@requires_db
def test_record_review_plane_only_anchor_and_run_id(engine) -> None:
    task_id = _task(engine, PREFIX + "record")
    plane = _agent(engine, "plane", 997011, project_id=PROJECT)
    worker = _agent(engine, "worker", 997012, task_id)
    # No reviewer seat to declare or claim from.
    with pytest.raises(RoleError, match="review-subagent"):
        _agent(engine, "reviewer", 997013, task_id)
    slot = request_review(engine, task_id, "code-review", agent_id=plane,
                          base_commit="aaa111", head_commit="bbb222",
                          step_id="feature-v2-07-code-review")
    # Worker recording refused (wrong seat: record_review is plane-called).
    with pytest.raises(RoleError):
        record_review(engine, slot["review_id"], "PASS", [],
                      agent_id=worker, run_id="a0a-record-run")
    # Plane recording without run provenance refused on form v2.
    with pytest.raises(ValueError, match="run_id"):
        record_review(engine, slot["review_id"], "PASS", [], agent_id=plane)
    row = record_review(
        engine, slot["review_id"], "FAIL",
        [{"finding": "F1", "severity": "major", "text": "bug"}],
        agent_id=plane, run_id="a0a-record-run")
    assert row["filled_by"] == plane
    assert row["findings"][0]["author"] == "review-subagent:a0a-record-run"
    assert row["findings"][0]["filled_by"] is None
    notice = engine.fetchone(
        """SELECT body FROM notices WHERE task_id = %s
           AND notice_type = 'review_recorded' AND recipient_role = 'plane'""",
        (task_id,))
    body = json.loads(notice["body"])
    assert body["recorder"] == plane and body["run_id"] == "a0a-record-run"
    assert body["actor"] == "review-subagent"
    stored = engine.fetchone(
        """SELECT reviewer, run_id, parent_plane, base_commit, head_commit
           FROM reviews WHERE review_id = %s""", (slot["review_id"],))
    assert stored["reviewer"] == "review-subagent:a0a-record-run"
    assert stored["run_id"] == "a0a-record-run"
    assert stored["parent_plane"] == plane
    assert stored["base_commit"] == "aaa111"
    assert stored["head_commit"] == "bbb222"
    # Recorded once only.
    with pytest.raises(ValueError, match="already recorded"):
        record_review(engine, slot["review_id"], "PASS", [],
                      agent_id=plane, run_id="a0a-record-run-2")


# --- A-slots author/filled_by ------------------------------------------------

@requires_db
def test_fn_author_never_fills_human_override(engine) -> None:
    task_id = _task(engine, PREFIX + "fn")
    plane = _agent(engine, "plane", 997021, project_id=PROJECT)
    worker = _agent(engine, "worker", 997022, task_id)
    author = "review-subagent:a0a-fn-run"
    slot = request_review(engine, task_id, "code-review", agent_id=plane,
                          base_commit="aaa111", head_commit="bbb222")
    record_review(engine, slot["review_id"], "FAIL",
                  [{"finding": "F1", "text": "bug"}],
                  agent_id=plane, run_id="a0a-fn-run")
    # The Fn author never fills its own Fn: author-conflict refusal.
    with pytest.raises(ValueError, match="author conflict.*may not fill"):
        resolve_slot(engine, task_id, "F", "1", "resolved", "fix it",
                     resolution="fixed", evidence="x", agent_id=author)
    # Worker fills the Fn: author/filled_by shape in the ledger.
    result = resolve_slot(engine, task_id, "F", "1", "resolved", "fixed",
                          resolution="patched", evidence="diff",
                          confidence="high", agent_id=worker)
    assert result["author"] == author
    assert result["filled_by"] == worker
    # Human override fills anytime, stamped + audited.
    _submit_slots(engine, task_id, {f"fn_{slot['review_id']}_0": "DEFER"})
    row = engine.fetchone("SELECT findings FROM reviews WHERE review_id = %s",
                          (slot["review_id"],))
    finding = json.loads(row["findings"])[0]
    assert finding["author"] == author and finding["filled_by"] == "human"
    human_rows = ledger_rows(engine, task_id=task_id, resolved_by="human")
    assert human_rows and human_rows[0]["filled_by"] == "human"
    audit = engine.fetchone(
        """SELECT COUNT(*) AS n FROM audit_trail
           WHERE entity_id = %s AND action LIKE 'slot:F%%:human-fill'""",
        (task_id,))
    assert audit["n"] >= 1


@requires_db
def test_qa_author_and_author_fill_refusal(engine) -> None:
    task_id = _task(engine, PREFIX + "qa")
    worker = _agent(engine, "worker", 997031, task_id)
    plane = _agent(engine, "plane", 997032, project_id=PROJECT)
    row = ask_qa(engine, task_id, "preference?", agent_id=worker,
                 slot_ref="1", human_trigger="human-only-info")
    assert row["author"] == worker and row["filled_by"] is None
    # Worker authored Q1 via a failed attempt; filling it is refused.
    resolve_slot(engine, task_id, "Q", "1", "failed", "checked",
                 evidence="charter", agent_id=worker)
    with pytest.raises(ValueError, match="author conflict"):
        resolve_slot(engine, task_id, "Q", "1", "resolved", "answer",
                     resolution="blue", evidence="x", agent_id=worker)
    result = resolve_slot(engine, task_id, "Q", "1", "resolved", "answer",
                          resolution="blue", evidence="precedent",
                          agent_id=plane)
    assert result["filled_by"] == plane


# --- spawn fail-fast / backoff / dead-letter / cancel ------------------------

class _FailingAdapter(Adapter):
    harness = "fake"

    def spawn(self, role, task_id, phase, prompt, cwd, log_dir):
        raise RuntimeError("boom")


class _OkAdapter(Adapter):
    harness = "fake"

    def spawn(self, role, task_id, phase, prompt, cwd, log_dir):
        return SpawnResult(12345, "fake", "sess", "/tmp/x.log", ["fake"])


@requires_db
def test_spawn_backoff_dead_letter_after_5(engine, tmp_path) -> None:
    task_id = _task(engine, PREFIX + "retry")
    spawn_tool(engine, "worker", task_id, "impl")
    now = now_epoch()
    for attempt in range(1, 6):
        results = consume_spawn_notices(
            engine, "codex", str(tmp_path), adapter=_FailingAdapter(), now=now)
        mine = [r for r in results if r["task_id"] == task_id]
        assert len(mine) == 1 and not mine[0]["spawned"]
        if attempt < 5:
            assert mine[0]["attempts"] == attempt
            assert mine[0]["next_retry_at"] == now + spawn_backoff_seconds(attempt)
            # Inside the backoff window: skipped, no new attempt.
            skipped = consume_spawn_notices(
                engine, "codex", str(tmp_path), adapter=_FailingAdapter(),
                now=now + 1)
            assert [r for r in skipped if r["task_id"] == task_id][0]["skipped"] == "backoff"
            now = mine[0]["next_retry_at"]
        else:
            assert mine[0]["dead_letter"] is True
    row = engine.fetchone(
        """SELECT is_pending, spawn_attempts, spawn_dead_letter FROM notices
           WHERE task_id = %s AND notice_type = 'spawn'""", (task_id,))
    assert row["is_pending"] is False and row["spawn_attempts"] == 5
    assert row["spawn_dead_letter"] is True
    alert = engine.fetchone(
        """SELECT recipient_role FROM notices WHERE task_id = %s
           AND notice_type = 'spawn_dead_letter' AND is_pending""", (task_id,))
    assert alert is not None and alert["recipient_role"] == "plane"


@requires_db
def test_spawn_cancel_when_phase_closes(engine, tmp_path) -> None:
    task_id = _task(engine, PREFIX + "cancel")
    spawn_tool(engine, "worker", task_id, "impl")
    engine.execute("UPDATE tasks SET phase = 'fix' WHERE task_id = %s", (task_id,))
    results = consume_spawn_notices(
        engine, "codex", str(tmp_path), adapter=_OkAdapter(), now=now_epoch())
    mine = [r for r in results if r["task_id"] == task_id]
    assert mine and mine[0]["cancelled"] is True and not mine[0]["spawned"]
    row = engine.fetchone(
        """SELECT is_pending, spawn_cancelled FROM notices
           WHERE task_id = %s AND notice_type = 'spawn'""", (task_id,))
    assert row["is_pending"] is False and row["spawn_cancelled"] is True


@requires_db
def test_spawn_exec_missing_fail_fast(engine, tmp_path, monkeypatch) -> None:
    task_id = _task(engine, PREFIX + "noexec")
    spawn_tool(engine, "worker", task_id, "impl")
    monkeypatch.setenv("PATH", str(tmp_path))  # no codex binary anywhere
    check = check_spawn_exec(engine, "codex", "test-node")
    assert check["available"] is False
    assert "manual boot is the path" in check["message"]
    # Deduped while pending.
    assert check_spawn_exec(engine, "codex", "test-node")["notice_id"] == check["notice_id"]
    results = consume_spawn_notices(engine, "codex", str(tmp_path),
                                    now=now_epoch())
    mine = [r for r in results if r["task_id"] == task_id]
    assert mine and mine[0]["dead_letter"] is True
    assert mine[0]["attempts"] == 0  # zero retry


# --- guard Bash gating ---------------------------------------------------------

@requires_db
def test_guard_bash_redirect_heredoc_domain(engine, tmp_path) -> None:
    root = str(tmp_path)
    (tmp_path / "0.scratch").mkdir()
    # No reviewer domain at all: even scratch writes are denied by name.
    denied = guard_check(engine, "Bash", command="echo hi > 0.scratch/r.md",
                         cwd=root, project_root=root, role="reviewer")
    assert not denied["allowed"] and denied["rule"] == "rule-3"
    assert "review-subagent" in denied["reason"]
    # The plane (whose review-subagent is read-only) keeps the scratch
    # domain: scratch ok, project file denied (redirect + heredoc + tee).
    ok = guard_check(engine, "Bash", command="echo hi > 0.scratch/r.md",
                     cwd=root, project_root=root, role="plane")
    assert ok["allowed"], ok
    for command in ("echo hi > src/x.py",
                    "cat > src/x.py <<EOF\nhi\nEOF",
                    "cat <<EOF | tee src/y.py\nhi\nEOF",
                    "echo hi >> README.md"):
        verdict = guard_check(engine, "Bash", command=command, cwd=root,
                              project_root=root, role="plane")
        assert not verdict["allowed"], (command, verdict)
        verdict = guard_check(engine, "Bash", command=command, cwd=root,
                              project_root=root, role="reviewer")
        assert not verdict["allowed"], (command, verdict)
    # Worker outside worktree denied.
    assert not guard_check(engine, "Bash", command="echo x > src/x.py",
                           cwd=root, project_root=root, role="worker",
                           slug="mytask")["allowed"]
    # Secrets via redirect denied for every role.
    assert not guard_check(engine, "Bash", command="echo x > ~/.ssh/evil",
                           cwd=root, project_root=root, role="helper")["allowed"]
    # Plane Edit domain matches Bash domain; reviewer has none.
    assert guard_check(engine, "Write", path="0.scratch/r.md", cwd=root,
                       project_root=root, role="plane")["allowed"]
    assert not guard_check(engine, "Write", path="src/x.py", cwd=root,
                           project_root=root, role="plane")["allowed"]
    assert not guard_check(engine, "Write", path="0.scratch/r.md", cwd=root,
                           project_root=root, role="reviewer")["allowed"]
    # A reviewer seat may not stop servers (it does not exist).
    assert not guard_check(
        engine, "Bash", command=".history/_bin/linux/server.sh t stop",
        cwd=root, project_root=root, role="reviewer", slug="t")["allowed"]


# --- task-scoped reads ---------------------------------------------------------

@requires_db
def test_task_scoped_reads_worker_only(engine) -> None:
    task_a = _task(engine, PREFIX + "scope-a")
    task_b = _task(engine, PREFIX + "scope-b")
    worker = _agent(engine, "worker", 997041, task_a)
    # No reviewer seat exists to scope reads for.
    with pytest.raises(RoleError, match="review-subagent"):
        _agent(engine, "reviewer", 997042, task_a)
    plane = _agent(engine, "plane", 997043, project_id=PROJECT)
    for task_id in (task_a, task_b, None):
        engine.execute(
            """INSERT INTO notices (task_id, recipient_role, notice_type,
                                    body, is_pending, created_at)
               VALUES (%s, 'worker', 'a0a-scope', '{}', true, %s)""",
            (task_id, now_epoch()))
        engine.execute(
            """INSERT INTO inbox (task_id, sender, recipient_role,
                                  message_type, body, status, created_at)
               VALUES (%s, 'plane', 'worker', 'a0a-scope', '{}', 'HELD', %s)""",
            (task_id, now_epoch()))
    for agent in (worker,):
        notices = get_notices(engine, recipient_role="worker", agent_id=agent)
        seen = {n["task_id"] for n in notices if n["notice_type"] == "a0a-scope"}
        assert seen == {task_a, None}, seen
        inbox = get_inbox(engine, recipient_role="worker", agent_id=agent)
        seen = {n["task_id"] for n in inbox if n["message_type"] == "a0a-scope"}
        assert seen == {task_a, None}, seen
        st = status(engine, agent_id=agent)
        assert st["task_id"] == task_a
        assert sum(st["tasks_by_status"].values()) == 1
    # Detail fetch of another task's notice refused by name.
    other = engine.fetchone(
        """SELECT notice_id FROM notices WHERE task_id = %s
           AND notice_type = 'a0a-scope'""", (task_b,))
    with pytest.raises(ValueError, match="cross-task"):
        get_notices(engine, notice_id=other["notice_id"], agent_id=worker)
    # Plane project scope unchanged: sees both tasks.
    notices = get_notices(engine, recipient_role="worker", agent_id=plane)
    seen = {n["task_id"] for n in notices if n["notice_type"] == "a0a-scope"}
    assert {task_a, task_b, None} <= seen
    assert sum(status(engine, agent_id=plane)["tasks_by_status"].values()) >= 2
