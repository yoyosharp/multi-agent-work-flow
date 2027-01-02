"""Phase 3 tests: plane tools (create_task, update_task, load_config, spawn,
ratify, transition, closecheck, request_review, prepare_delivery) + the
migration-0003 phase-status state.

Needs a live Postgres (the local dev cluster, database `workflow`). Skipped
when the DB is unreachable — but Phase 3 is only verified when they run.

Scratch rows use task/agent ids prefixed `test-phase3-` and are deleted in
finally blocks, so the dev DB is left clean (the audit trail is append-only
by design and keeps its rows).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_app.audit import record_audit, verify_chain
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.evidence import git_blob_sha
from workflow_app.plane import (
    closecheck,
    create_task,
    load_config_tool,
    prepare_delivery,
    ratify,
    request_review,
    spawn,
    transition,
    update_task,
)
from workflow_app.roles import RoleError, declare_role

APP_DIR = Path(__file__).resolve().parent.parent

PROJECT = "national-asset-income-db"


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


def _ensure_project(engine) -> None:
    engine.execute(
        """INSERT INTO projects (project_id, name) VALUES (%s, %s)
           ON CONFLICT (project_id) DO NOTHING""",
        (PROJECT, PROJECT),
    )


def _insert_task(engine, task_id: str, form_id: str = "bugfix", status: str = "PLANNED",
                 phase: str = "charter", goal: str = "test task") -> None:
    _ensure_project(engine)
    engine.execute(
        """INSERT INTO tasks (task_id, project_id, form_id, form_version, status, phase, goal)
           VALUES (%s, %s, %s, 2, %s, %s, %s)""",
        (task_id, PROJECT, form_id, status, phase, goal),
    )


def _cleanup_task(engine, task_id: str) -> None:
    for table in ("claims", "notices", "inbox", "qa", "reviews", "worklog",
                  "artifacts", "decisions", "metrics"):
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


def _insert_claim(engine, task_id: str, phase: str, worker_id: str,
                  status: str = "DECLARED", tokens=None, reason: str = "evidence") -> int:
    row = engine.fetchone(
        """INSERT INTO claims (task_id, worker_id, phase, resource_tokens, status, reason)
           VALUES (%s, %s, %s, %s, %s, %s) RETURNING claim_id""",
        (task_id, worker_id, phase, json.dumps(tokens or ["impl"]), status, reason),
    )
    return row["claim_id"]


def _worker_agent_id(engine, pid: int = 99991, task_id: str | None = None) -> str:
    row = declare_role(engine, "worker", task_id=task_id, pid=pid, harness="test")
    return row["agent_id"]


@requires_db
def test_create_task_creates_planned_at_first_phase():
    engine = connect(load_config().db_dsn)
    try:
        task = create_task(engine, "bugfix", "the login returns 500 on an expired token",
                           PROJECT)
        assert task["status"] == "PLANNED"
        assert task["phase"] == "intake"  # bugfix v3 first phase, plane-owned
        assert task["form_version"] == 5
        assert task["form_id"] == "bugfix"
        assert task["task_id"].startswith("20") and "login-returns-500" in task["task_id"]
    finally:
        _cleanup_task(engine, task["task_id"]) if "task" in locals() else None
        engine.close()


@requires_db
def test_create_task_feature_starts_at_intake():
    engine = connect(load_config().db_dsn)
    try:
        task = create_task(engine, "feature", "add a dashboard", PROJECT,
                           task_id="test-phase3-feature-1")
        assert task["phase"] == "intake"
        assert task["status"] == "PLANNED"
    finally:
        _cleanup_task(engine, "test-phase3-feature-1")
        engine.close()


@requires_db
def test_create_task_rejects_unknown_form_project_and_empty_goal():
    engine = connect(load_config().db_dsn)
    try:
        with pytest.raises(ValueError, match="no such form"):
            create_task(engine, "nope", "goal", PROJECT)
        with pytest.raises(ValueError, match="no such project"):
            create_task(engine, "bugfix", "goal", "no-such-project")
        with pytest.raises(ValueError, match="non-empty goal"):
            create_task(engine, "bugfix", "   ", PROJECT)
        with pytest.raises(ValueError, match="already exists"):
            create_task(engine, "bugfix", "goal", PROJECT,
                        task_id="test-phase3-dup")
            create_task(engine, "bugfix", "goal", PROJECT,
                        task_id="test-phase3-dup")
    finally:
        _cleanup_task(engine, "test-phase3-dup")
        engine.close()


@requires_db
def test_create_task_is_plane_only():
    engine = connect(load_config().db_dsn)
    try:
        worker = _worker_agent_id(engine)
        with pytest.raises(RoleError):
            create_task(engine, "bugfix", "goal", PROJECT, agent_id=worker)
    finally:
        engine.execute("DELETE FROM agents WHERE agent_id LIKE 'test:%'")
        engine.close()


@requires_db
def test_update_task_goal_only():
    engine = connect(load_config().db_dsn)
    try:
        _insert_task(engine, "test-phase3-upd", goal="old goal")
        updated = update_task(engine, "test-phase3-upd", goal="new goal")
        assert updated["goal"] == "new goal"
        assert updated["status"] == "PLANNED"  # status untouched
        with pytest.raises(ValueError, match="something to update"):
            update_task(engine, "test-phase3-upd")
        with pytest.raises(ValueError, match="no such task"):
            update_task(engine, "test-phase3-nope", goal="x")
    finally:
        _cleanup_task(engine, "test-phase3-upd")
        engine.close()


@requires_db
def test_load_config_reads_effective_and_updates_with_audit():
    engine = connect(load_config().db_dsn)
    try:
        # Read: the global ladder defaults are served.
        result = load_config_tool(engine)
        keys = {row["config_key"] for row in result["config"]}
        assert "ladder.hot" in keys and "ladder.watch" in keys
        # A project-level row overrides the global row with the same key.
        engine.execute(
            """INSERT INTO config (config_key, scope, project_id, config_value)
               VALUES ('ladder.hot', 'project', %s, '7')
               ON CONFLICT DO NOTHING""",
            (PROJECT,),
        )
        result = load_config_tool(engine, project_id=PROJECT)
        hot = [r for r in result["config"] if r["config_key"] == "ladder.hot"][0]
        assert hot["config_value"] == 7 and hot["scope"] == "project"
        # Update a global key: the row changes and the audit trail records it.
        before = engine.fetchone("SELECT max(audit_id) AS m FROM audit_trail")["m"]
        updated = load_config_tool(engine, config_key="ladder.backoff_after",
                                   config_value=5)
        assert updated["value"] == 5
        row = engine.fetchone(
            "SELECT config_value FROM config WHERE scope = 'global' "
            "AND config_key = 'ladder.backoff_after'")
        assert json.loads(row["config_value"]) == 5
        audit = engine.fetchone(
            "SELECT * FROM audit_trail WHERE audit_id > %s AND entity = 'config'",
            (before or 0,))
        assert audit is not None and "backoff_after" in audit["entity_id"]
        # Unknown key raises; a worker may not call it.
        with pytest.raises(ValueError, match="no such config key"):
            load_config_tool(engine, config_key="ladder.nope")
        worker = _worker_agent_id(engine, pid=99992)
        with pytest.raises(RoleError):
            load_config_tool(engine, agent_id=worker)
    finally:
        engine.execute(
            "DELETE FROM config WHERE scope = 'project' AND project_id = %s "
            "AND config_key = 'ladder.hot'",
            (PROJECT,),
        )
        engine.execute(
            "UPDATE config SET config_value = '3' WHERE scope = 'global' "
            "AND config_key = 'ladder.backoff_after'")
        engine.execute("DELETE FROM agents WHERE agent_id LIKE 'test:%'")
        engine.close()


@requires_db
def test_spawn_records_notice_and_blocks_duplicates_and_live_worker():
    engine = connect(load_config().db_dsn)
    try:
        _insert_task(engine, "test-phase3-spawn", phase="impl")
        spawned = spawn(engine, "worker", "test-phase3-spawn", "impl")
        assert spawned["spawned"] is True
        notice = engine.fetchone(
            "SELECT * FROM notices WHERE task_id = %s AND notice_type = 'spawn'",
            ("test-phase3-spawn",))
        assert notice is not None and notice["recipient_role"] == "worker"
        assert json.loads(notice["body"])["phase"] == "impl"
        # A second spawn for the same task + phase is blocked (pending notice).
        with pytest.raises(RoleError, match="duplicate spawn"):
            spawn(engine, "worker", "test-phase3-spawn", "impl")
        # Unknown role / task / phase are refused.
        with pytest.raises(RoleError, match="unknown role"):
            spawn(engine, "nope", "test-phase3-spawn", "impl")
        with pytest.raises(ValueError, match="no such task"):
            spawn(engine, "worker", "test-phase3-nope", "impl")
        with pytest.raises(ValueError, match="not in form"):
            spawn(engine, "worker", "test-phase3-spawn", "nope-phase")
        # A live worker owning the task blocks the spawn (no-fix-worker).
        _insert_task(engine, "test-phase3-spawn2", phase="impl")
        worker = _worker_agent_id(engine, pid=99993, task_id="test-phase3-spawn2")
        _insert_claim(engine, "test-phase3-spawn2", "impl", worker, status="EXECUTING")
        with pytest.raises(RoleError, match="no-fix-worker"):
            spawn(engine, "worker", "test-phase3-spawn2", "impl")
        # A stale worker does not own it: age the heartbeat past stale_after.
        engine.execute(
            "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
            (now_epoch() - 2 * 3600, worker))
        spawned2 = spawn(engine, "worker", "test-phase3-spawn2", "impl")
        assert spawned2["spawned"] is True
    finally:
        _cleanup_task(engine, "test-phase3-spawn")
        _cleanup_task(engine, "test-phase3-spawn2")
        engine.execute("DELETE FROM agents WHERE agent_id LIKE 'test:%'")
        engine.close()


@requires_db
def test_ratify_grants_first_phase_and_reverifies_previous_close_evidence():
    engine = connect(load_config().db_dsn)
    try:
        # Bugfix at impl: the prerequisite is the charter's brief-impl.md.
        # The first phase has no previous CLOSE, so the gate-command /
        # diff checks pass vacuously and the claim is granted.
        _insert_task(engine, "test-phase3-ratify", phase="impl")
        engine.execute(
            """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref)
               VALUES (%s, 'brief-impl.md', 'charter', 'document', true, '')""",
            ("test-phase3-ratify",))
        claim_id = _insert_claim(engine, "test-phase3-ratify", "impl", "test:99994")
        result = ratify(engine, claim_id)
        assert result["ratified"] is True
        assert result["checks"]["claim_state"]["ok"] is True
        assert result["checks"]["phase_matches_task"]["ok"] is True
        assert result["checks"]["artifacts_exist"]["ok"] is True
        assert result["checks"]["evidence_shape"]["ok"] is True
        assert result["checks"]["gate_command"]["ok"] is True
        assert result["checks"]["diff_domain"]["ok"] is True
        claim = engine.fetchone(
            "SELECT status FROM claims WHERE claim_id = %s", (claim_id,))
        assert claim["status"] == "EXECUTING"
        # A missing prerequisite artifact is caught by the possible checks.
        _insert_task(engine, "test-phase3-ratify2", phase="impl")
        claim2 = _insert_claim(engine, "test-phase3-ratify2", "impl", "test:99995")
        result2 = ratify(engine, claim2)
        assert result2["ratified"] is False
        assert "brief-impl.md" in result2["checks"]["artifacts_exist"]["missing"]
        # Previous phase impl closes on a plane-check gate (code-review):
        # no gate-command close evidence exists for it, and ratify must
        # not demand any (2026-12-23 deadlock fix).
        _insert_task(engine, "test-phase3-ratify3",
                     status="WAITING_FOR_REVIEW", phase="code-review")
        for name, phase in (("brief-impl.md", "charter"), ("impl-commits", "impl")):
            engine.execute(
                """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref)
                   VALUES (%s, %s, %s, 'document', true, '')""",
                ("test-phase3-ratify3", name, phase))
        _insert_claim(engine, "test-phase3-ratify3", "impl", "test:99996",
                      status="RELEASED", tokens=["impl"])
        claim3 = _insert_claim(engine, "test-phase3-ratify3", "code-review",
                               "test:99996")
        result3 = ratify(engine, claim3)
        assert result3["ratified"] is True
        assert result3["checks"]["gate_command"]["ok"] is True
        assert result3["checks"]["diff_domain"]["ok"] is True
        # Stored close evidence (when present) still re-verifies.
        content = "def fix():\n    return True\n"
        evidence_impl = {
            "gate_command": {"command": "make check", "exit_code": 0,
                             "output": "all ok\n"},
            "diff": {"files": ["impl/fix.py"]},
            "excerpts": [{"path": "impl/fix.py", "sha": git_blob_sha(content),
                          "excerpt": "def fix():", "content": content}],
        }
        engine.execute(
            """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref)
               VALUES (%s, 'close-evidence', 'impl', 'document', false, %s)""",
            ("test-phase3-ratify3", json.dumps(evidence_impl)))
        # One ratification per phase: claim3 must leave EXECUTING
        # before a second ratify of the same phase can grant again
        # (DENIED here so the previous-phase lookup still sees impl).
        engine.execute("UPDATE claims SET status='DENIED' WHERE claim_id=%s",
                       (claim3,))
        claim4 = _insert_claim(engine, "test-phase3-ratify3", "code-review",
                               "test:99996")
        result4 = ratify(engine, claim4)
        assert result4["ratified"] is True
        assert result4["checks"]["gate_command"]["ok"] is True
        assert result4["checks"]["diff_domain"]["ok"] is True
        # An unknown claim is refused.
        with pytest.raises(ValueError, match="no such claim"):
            ratify(engine, 999999999)
    finally:
        _cleanup_task(engine, "test-phase3-ratify")
        _cleanup_task(engine, "test-phase3-ratify2")
        _cleanup_task(engine, "test-phase3-ratify3")
        engine.close()


@requires_db
def test_closecheck_verifies_submitted_evidence_and_stores_it():
    engine = connect(load_config().db_dsn)
    try:
        # Bugfix at charter: the worker holds a claim over ["docs"] and has
        # submitted the brief. closecheck verifies the evidence mechanically
        # (decision #15) and stores it as a close-evidence artifact.
        _insert_task(engine, "test-phase3-close")
        claim_id = _insert_claim(engine, "test-phase3-close", "charter",
                                 "test:99990", tokens=["docs"])
        engine.execute(
            """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref)
               VALUES (%s, 'brief-impl.md', 'charter', 'document', true, '')""",
            ("test-phase3-close",))
        content = "the brief\n"
        evidence = {
            "gate_command": {"command": "make check", "exit_code": 0,
                             "output": "ok\n"},
            "diff": {"files": ["docs/brief.md"]},
            "excerpts": [{"path": "docs/brief.md", "sha": git_blob_sha(content),
                          "excerpt": "the brief", "content": content}],
        }
        result = closecheck(engine, "test-phase3-close", evidence)
        assert result["passed"] is True
        assert result["phase"] == "charter"
        assert result["checks"]["gate_command"]["ok"] is True
        assert result["checks"]["diff_domain"]["ok"] is True
        assert result["checks"]["excerpt_consistency"]["ok"] is True
        assert result["checks"]["artifacts_exist"]["ok"] is True
        assert result["checks"]["claim"]["ok"] is True
        stored = engine.fetchone(
            """SELECT content_ref FROM artifacts WHERE task_id = %s
               AND name = 'close-evidence' AND phase = 'charter'""",
            ("test-phase3-close",))
        assert stored is not None
        assert json.loads(stored["content_ref"]) == evidence
        # A failing gate command fails the check (and is still stored).
        bad = dict(evidence)
        bad["gate_command"] = {"command": "make check", "exit_code": 1,
                               "output": "boom\n"}
        result2 = closecheck(engine, "test-phase3-close", bad)
        assert result2["passed"] is False
        assert result2["checks"]["gate_command"]["ok"] is False
        # No holding claim: the claim check fails.
        _insert_task(engine, "test-phase3-close2")
        result3 = closecheck(engine, "test-phase3-close2", evidence)
        assert result3["passed"] is False
        assert result3["checks"]["claim"]["ok"] is False
    finally:
        _cleanup_task(engine, "test-phase3-close")
        _cleanup_task(engine, "test-phase3-close2")
        engine.close()


@requires_db
def test_transition_moves_phase_and_derives_status():
    engine = connect(load_config().db_dsn)
    try:
        # Bugfix at charter (PLANNED): brief exists, the charter-gate
        # decision is recorded -> transition to impl sets IN_PROGRESS and
        # releases the charter claim (decision #14).
        _insert_task(engine, "test-phase3-trans")
        _insert_claim(engine, "test-phase3-trans", "charter", "test:99991",
                      status="EXECUTING", tokens=["docs"])
        engine.execute(
            """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref)
               VALUES (%s, 'brief-impl.md', 'charter', 'document', true, '')""",
            ("test-phase3-trans",))
        with pytest.raises(ValueError, match="no RELEASED decision recorded for human gate"):
            transition(engine, "test-phase3-trans", "impl")
        engine.execute(
            """INSERT INTO decisions (task_id, gate, verdict, decided_by, status)
               VALUES (%s, 'charter-gate', 'proceed', 'human', 'RELEASED')""",
            ("test-phase3-trans",))
        moved = transition(engine, "test-phase3-trans", "impl")
        assert moved["phase"] == "impl" and moved["status"] == "IN_PROGRESS"
        claim = engine.fetchone(
            "SELECT status FROM claims WHERE task_id = %s AND phase = 'charter'",
            ("test-phase3-trans",))
        assert claim["status"] == "RELEASED"
        # Backward, same-phase, unknown-phase and terminal moves are refused.
        with pytest.raises(ValueError, match="cannot move backward"):
            transition(engine, "test-phase3-trans", "charter")
        with pytest.raises(ValueError, match="already at phase"):
            transition(engine, "test-phase3-trans", "impl")
        with pytest.raises(ValueError, match="not in form"):
            transition(engine, "test-phase3-trans", "nope-phase")
        # Cancel is human-order only: an agent cancel is refused with or
        # without evidence; the human order needs verbatim evidence.
        with pytest.raises(ValueError, match="human-order only"):
            transition(engine, "test-phase3-trans", to_status="CANCEL")
        with pytest.raises(ValueError, match="human-order only"):
            transition(engine, "test-phase3-trans", to_status="CANCEL",
                       evidence="agent: drop it")
        with pytest.raises(ValueError, match="cancelling needs evidence"):
            transition(engine, "test-phase3-trans", to_status="CANCEL",
                       human_order=True)
        cancelled = transition(engine, "test-phase3-trans",
                               to_status="CANCEL", evidence="human: drop it",
                               human_order=True)
        assert cancelled["status"] == "CANCEL" and cancelled["phase"] == "impl"
        with pytest.raises(ValueError, match="terminal"):
            transition(engine, "test-phase3-trans", "fix")
        # A status-only move to anything but CANCEL is refused.
        _insert_task(engine, "test-phase3-trans2")
        with pytest.raises(ValueError, match="only for CANCEL"):
            transition(engine, "test-phase3-trans2", to_status="DONE")
    finally:
        _cleanup_task(engine, "test-phase3-trans")
        _cleanup_task(engine, "test-phase3-trans2")
        engine.close()


@requires_db
def test_transition_refuses_when_task_moved_since_read():
    """Lost-update guard: a task moved between transition's read and its
    write must be refused, not silently overwritten. The guard is the
    expected phase/status condition on the UPDATE plus a rowcount check.
    The concurrent move is simulated by wrapping engine.execute: when the
    guarded UPDATE is about to run, a competing UPDATE moves the task
    first (same connection, inside the transaction)."""
    engine = connect(load_config().db_dsn)
    try:
        # --- Phase-move lost update -------------------------------------
        _insert_task(engine, "test-phase3-lost-update")
        _insert_claim(engine, "test-phase3-lost-update", "charter", "test:99991",
                      status="EXECUTING", tokens=["docs"])
        engine.execute(
            """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref)
               VALUES (%s, 'brief-impl.md', 'charter', 'document', true, '')""",
            ("test-phase3-lost-update",))
        engine.execute(
            """INSERT INTO decisions (task_id, gate, verdict, decided_by, status)
               VALUES (%s, 'charter-gate', 'proceed', 'human', 'RELEASED')""",
            ("test-phase3-lost-update",))
        original_execute = engine.execute
        raced = {"done": False}

        def _racing_execute(query, params=None):
            if (not raced["done"] and "UPDATE tasks SET phase" in query
                    and "IS NOT DISTINCT FROM" in query):
                raced["done"] = True
                original_execute(
                    "UPDATE tasks SET phase = 'fix', status = 'IN_PROGRESS', "
                    "updated_at = %s WHERE task_id = %s",
                    (now_epoch(), "test-phase3-lost-update"),
                )
            return original_execute(query, params)

        engine.execute = _racing_execute
        try:
            with pytest.raises(ValueError, match="moved since this call read it"):
                transition(engine, "test-phase3-lost-update", "impl")
        finally:
            engine.execute = original_execute
        assert raced["done"], "the race did not trigger — the guard was not exercised"
        # The failed transition rolled back, so the task is untouched.
        task = engine.fetchone(
            "SELECT phase, status FROM tasks WHERE task_id = %s",
            ("test-phase3-lost-update",))
        assert task["phase"] == "charter" and task["status"] == "PLANNED"

        # --- CANCEL: human-order only, unconditional override -----------
        # The human-order cancel path has no guarded UPDATE (it overrides
        # gates/claims/pause/park), so there is no lost-update race to
        # exercise; an agent cancel is refused, the human order lands.
        _insert_task(engine, "test-phase3-lost-update-cancel")
        with pytest.raises(ValueError, match="human-order only"):
            transition(engine, "test-phase3-lost-update-cancel",
                       to_status="CANCEL", evidence="agent: drop it")
        cancelled = transition(engine, "test-phase3-lost-update-cancel",
                               to_status="CANCEL", evidence="human: drop it",
                               human_order=True)
        assert cancelled["status"] == "CANCEL"
        assert cancelled["phase"] == "charter"
    finally:
        _cleanup_task(engine, "test-phase3-lost-update")
        _cleanup_task(engine, "test-phase3-lost-update-cancel")
        engine.close()


@requires_db
def test_transition_reopen_edge_needs_a_cr():
    engine = connect(load_config().db_dsn)
    try:
        # A DONE task reopens to an IN_PROGRESS phase only with the CR
        # recorded as evidence (decision #9). The leaving phase's gate and
        # artifacts still apply: done's gate is human-review, its required
        # artifact is manual-testing.md.
        _insert_task(engine, "test-phase3-reopen", status="DONE", phase="done")
        engine.execute(
            """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref)
               VALUES (%s, 'manual-testing.md', 'done', 'document', true, '')""",
            ("test-phase3-reopen",))
        engine.execute(
            """INSERT INTO decisions (task_id, gate, verdict, decided_by, status)
               VALUES (%s, 'human-review', 'PASS', 'human', 'RELEASED')""",
            ("test-phase3-reopen",))
        with pytest.raises(ValueError, match="reopening a DONE task needs evidence"):
            transition(engine, "test-phase3-reopen", "impl")
        moved = transition(engine, "test-phase3-reopen", "impl",
                           evidence="CR-7: the fix regressed the report")
        assert moved["phase"] == "impl" and moved["status"] == "IN_PROGRESS"
    finally:
        _cleanup_task(engine, "test-phase3-reopen")
        engine.close()


@requires_db
def test_migration_0003_phase_statuses_and_renamed_gates():
    # Decision #14: every seeded phase carries a declared status, and the
    # transition table's gate names match the form registry's.
    engine = connect(load_config().db_dsn)
    try:
        forms = engine.fetchall("SELECT form_id, phases FROM forms")
        assert {row["form_id"] for row in forms} == {
            "feature", "bugfix", "snippet-review"}
        for row in forms:
            for entry in json.loads(row["phases"]):
                assert entry.get("status") in (
                    "PLANNED", "IN_PROGRESS", "IN_REVIEW", "WAITING_FOR_REVIEW",
                    "DONE", "DELIVERED"), (
                    f"{row['form_id']}/{entry.get('phase')} has no declared status")
        gates = {row["gate"] for row in engine.fetchall(
            "SELECT DISTINCT gate FROM transitions")}
        assert "charter-gate" in gates and "section-3-1" in gates
        assert "charter" not in gates and "impl-close" not in gates
        # Form v2 (feature): review phases wait WAITING_FOR_REVIEW, and
        # the transition table carries those moves.
        waiting = {(row["from_status"], row["to_status"]) for row in engine.fetchall(
            "SELECT from_status, to_status FROM transitions "
            "WHERE to_status = 'WAITING_FOR_REVIEW'")}
        assert ("IN_PROGRESS", "WAITING_FOR_REVIEW") in waiting
        v2 = next(row for row in forms
                  if row["form_id"] == "feature"
                  and any(e.get("phase") == "code-review"
                          for e in json.loads(row["phases"])))
        assert {e["phase"]: e["status"] for e in json.loads(v2["phases"])}[
            "code-review"] == "WAITING_FOR_REVIEW"
    finally:
        engine.close()


@requires_db
def test_request_review_reserves_slot_and_notifies():
    engine = connect(load_config().db_dsn)
    try:
        _insert_task(engine, "test-phase3-review", phase="impl")
        slot = request_review(engine, "test-phase3-review", "code-review",
                              base_commit="aaa111", head_commit="bbb222",
                              step_id="bugfix-v2-04-code-review")
        assert slot["review_id"] is not None and slot["verdict"] is None
        # No reviewer seat: the slot is a review-subagent assignment.
        assert slot["actor"] == "review-subagent"
        assert slot["base_commit"] == "aaa111" and slot["head_commit"] == "bbb222"
        row = engine.fetchone(
            "SELECT * FROM reviews WHERE review_id = %s", (slot["review_id"],))
        assert row["phase"] == "code-review" and row["verdict"] is None
        assert row["base_commit"] == "aaa111" and row["head_commit"] == "bbb222"
        assert row["step_id"] == "bugfix-v2-04-code-review"
        notice = engine.fetchone(
            "SELECT * FROM notices WHERE task_id = %s "
            "AND notice_type = 'review_subagent_assignment'",
            ("test-phase3-review",))
        assert notice is not None and notice["recipient_role"] == "plane"
        body = json.loads(notice["body"])
        assert body["review_id"] == slot["review_id"]
        assert body["actor"] == "review-subagent"
        assert body["base_commit"] == "aaa111" and body["head_commit"] == "bbb222"
        with pytest.raises(ValueError, match="not in form"):
            request_review(engine, "test-phase3-review", "nope-phase")
        worker = _worker_agent_id(engine, pid=99997)
        with pytest.raises(RoleError):
            request_review(engine, "test-phase3-review", "code-review",
                           agent_id=worker)
    finally:
        _cleanup_task(engine, "test-phase3-review")
        engine.execute("DELETE FROM agents WHERE agent_id LIKE 'test:%'")
        engine.close()


@requires_db
def test_prepare_delivery_preflight_and_cherry_pick_list():
    engine = connect(load_config().db_dsn)
    try:
        _insert_task(engine, "test-phase3-deliver",
                     status="WAITING_FOR_REVIEW", phase="final-review")
        with pytest.raises(ValueError, match="not DONE"):
            prepare_delivery(engine, "test-phase3-deliver")
        engine.execute(
            "UPDATE tasks SET status = 'DONE', phase = 'done' WHERE task_id = %s",
            ("test-phase3-deliver",))
        # No human-review PASS yet -> pre-flight fails.
        with pytest.raises(ValueError, match="no human-review PASS"):
            prepare_delivery(engine, "test-phase3-deliver")
        engine.execute(
            """INSERT INTO decisions (task_id, gate, verdict, decided_by, status)
               VALUES (%s, 'human-review', 'PASS', 'human', 'RELEASED')""",
            ("test-phase3-deliver",))
        # No impl commits recorded yet -> pre-flight fails.
        with pytest.raises(ValueError, match="no impl commits recorded"):
            prepare_delivery(engine, "test-phase3-deliver")
        engine.execute(
            """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref)
               VALUES (%s, 'impl-commits', 'impl', 'document', true, %s),
                      (%s, 'TEST_-commits', 'unit-test', 'document', true, %s)""",
            ("test-phase3-deliver", '["abc123", "def456"]',
             "test-phase3-deliver", '["def456"]'),
        )
        result = prepare_delivery(engine, "test-phase3-deliver")
        assert result["cherry_pick"] == ["abc123"]
        assert result["test_commits_excluded"] == ["def456"]
        assert result["preflight"]["ok"] is True
        # A DEFER finding fails the pre-flight until it is waived/covered.
        engine.execute(
            """INSERT INTO reviews (task_id, phase, reviewer, verdict, findings)
               VALUES (%s, 'code-review', 'test:99998', 'FAIL',
                       '[{"finding": "F1", "verdict": "DEFER"}]')""",
            ("test-phase3-deliver",))
        with pytest.raises(ValueError, match="deferred item"):
            prepare_delivery(engine, "test-phase3-deliver")
    finally:
        _cleanup_task(engine, "test-phase3-deliver")
        engine.close()


@requires_db
def test_audit_chain_verifies_and_detects_a_break():
    engine = connect(load_config().db_dsn)
    try:
        with engine.transaction():
            record_audit(engine, "task", "test-phase3-audit", "create", "plane")
            record_audit(engine, "task", "test-phase3-audit", "update", "plane")
        result = verify_chain(engine)
        assert result["ok"] is True and result["rows"] >= 2
        # Tamper with one row's hash: the chain must break at that row.
        row = engine.fetchone(
            "SELECT audit_id FROM audit_trail WHERE entity_id = 'test-phase3-audit' "
            "ORDER BY audit_id DESC LIMIT 1")
        engine.execute(
            "UPDATE audit_trail SET row_hash = 'tampered' WHERE audit_id = %s",
            (row["audit_id"],))
        broken = verify_chain(engine)
        assert broken["ok"] is False and broken["break_at"] == row["audit_id"]
    finally:
        engine.execute(
            "DELETE FROM audit_trail WHERE entity_id = 'test-phase3-audit'")
        engine.close()
