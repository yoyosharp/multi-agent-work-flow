"""Full task run to DONE: a bugfix task walks every phase end to end
(create -> claim -> ratify -> submit -> closecheck -> transition -> ...
-> DONE -> prepare_delivery -> delivered), using the real tools.

Decisions #14 (status derived from phase) and #15 (the app verifies
submitted close evidence mechanically, never runs project code) unblocked
this run. Human-gate decisions are inserted as decisions rows directly:
fill_decision is Phase 5, so the production path for recording them is
not built yet — the rows are what fill_decision will write.

Needs a live Postgres (the local dev cluster, database `workflow`). Skipped
when the DB is unreachable — but the full run is only verified when it runs.

Scratch rows use task/agent ids prefixed `test-fullrun-` and are deleted in
the finally block, so the dev DB is left clean (the audit trail is
append-only by design and keeps its rows).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_app.audit import verify_chain
from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.evidence import git_blob_sha
from workflow_app.plane import (
    closecheck,
    create_task,
    prepare_delivery,
    ratify,
    request_review,
    transition,
)
from workflow_app.roles import declare_role
from workflow_app.worker import claim, record_review, submit_artifact

APP_DIR = Path(__file__).resolve().parent.parent

PROJECT = "national-asset-income-db"
TASK_ID = "test-fullrun-bugfix-1"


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


def _cleanup_task(engine, task_id: str) -> None:
    for table in ("claims", "notices", "inbox", "qa", "reviews", "worklog",
                  "artifacts", "decisions", "metrics"):
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


def _role(engine, role: str, pid: int, task_id: str | None = None,
          project_id: str | None = None) -> str:
    row = declare_role(engine, role, task_id=task_id, pid=pid, harness="test",
                       project_id=project_id)
    return row["agent_id"]


def _decide(engine, task_id: str, gate: str, verdict: str) -> None:
    """A human-gate decision, via the production path (Phase 5):
    fill_decision + release_decision — the decision is RELEASED, so the
    gate check accepts it."""
    from workflow_app.human import fill_decision, release_decision

    filled = fill_decision(engine, task_id, gate, verdict, decided_by="human")
    release_decision(engine, filled["decision_id"])


def _evidence(command: str, files: list[str], excerpt_path: str | None = None,
              excerpt_content: str | None = None) -> dict:
    """Valid close evidence: the gate command exited 0 with verbatim
    output, the diff lists the files, and the excerpt (when given) is a
    substring of content whose blob SHA matches the claim."""
    evidence: dict = {
        "gate_command": {"command": command, "exit_code": 0,
                         "output": f"{command}: ok\n"},
        "diff": {"files": list(files)},
        "excerpts": [],
    }
    if excerpt_path is not None and excerpt_content is not None:
        evidence["excerpts"] = [{
            "path": excerpt_path,
            "sha": git_blob_sha(excerpt_content),
            "excerpt": excerpt_content.splitlines()[0],
            "content": excerpt_content,
        }]
    return evidence


def _work_phase(engine, task_id: str, phase: str, worker_id: str,
                tokens: list[str], evidence: dict) -> None:
    """One work phase: claim -> ratify -> closecheck. The artifact
    submission is the caller's job (it differs per phase)."""
    result = claim(engine, task_id, phase, tokens, f"{phase} evidence",
                   agent_id=worker_id)
    assert result["granted"] is True, f"claim for {phase} was denied: {result}"
    ratified = ratify(engine, result["claim_id"])
    assert ratified["ratified"] is True, (
        f"ratify for {phase} refused: {ratified['checks']}")
    checked = closecheck(engine, task_id, evidence)
    assert checked["passed"] is True, (
        f"closecheck for {phase} failed: {checked['checks']}")


def _task(engine, task_id: str) -> dict:
    return engine.fetchone(
        "SELECT task_id, status, phase FROM tasks WHERE task_id = %s", (task_id,))


@requires_db
def test_bugfix_task_runs_to_delivered():
    engine = connect(load_config().db_dsn)
    try:
        _ensure_project(engine)
        plane_id = _role(engine, "plane", pid=91000, project_id=PROJECT)

        # create: PLANNED at intake (bugfix form v2 first phase).
        task = create_task(engine, "bugfix",
                           "the login returns 500 on an expired token",
                           PROJECT, task_id=TASK_ID, agent_id=plane_id)
        assert task["status"] == "PLANNED" and task["phase"] == "intake"
        assert task["form_version"] == 2
        worker_charter = _role(engine, "worker", pid=91001, task_id=TASK_ID)
        worker_impl = _role(engine, "worker", pid=91002, task_id=TASK_ID)
        worker_section = _role(engine, "worker", pid=91005, task_id=TASK_ID)
        worker_final = _role(engine, "worker", pid=91004, task_id=TASK_ID)

        # intake: claim, closecheck, charter-gate decision, move to charter
        # (intake carries the charter-gate in v2; intake.md is optional).
        _work_phase(engine, TASK_ID, "intake", worker_charter, ["docs"],
                    _evidence("make intake-check", ["docs/intake.md"],
                              "docs/intake.md", "the intake\n"))
        _decide(engine, TASK_ID, "charter-gate", "proceed")
        moved = transition(engine, TASK_ID, "charter", agent_id=plane_id)
        assert moved["phase"] == "charter" and moved["status"] == "PLANNED"

        # charter: brief, closecheck, move to impl (charter-gate already
        # RELEASED at intake).
        claim_result = claim(engine, TASK_ID, "charter", ["docs"],
                             "charter evidence", agent_id=worker_charter)
        assert claim_result["granted"] is True
        ratified = ratify(engine, claim_result["claim_id"])
        assert ratified["ratified"] is True
        submit_artifact(engine, TASK_ID, "brief-impl.md",
                        content_ref="# brief\nimpl brief text", agent_id=worker_charter)
        checked = closecheck(engine, TASK_ID, _evidence(
            "make charter-check", ["docs/brief.md"],
            "docs/brief.md", "the brief\n"))
        assert checked["passed"] is True
        moved = transition(engine, TASK_ID, "impl", agent_id=plane_id)
        assert moved["phase"] == "impl" and moved["status"] == "IN_PROGRESS"

        # impl: commits, closecheck, code-review PASS (with a FIX finding),
        # move to code-review (WAITING_FOR_REVIEW in v2).
        claim_result = claim(engine, TASK_ID, "impl", ["impl"],
                             "impl evidence", agent_id=worker_impl)
        assert claim_result["granted"] is True
        ratified = ratify(engine, claim_result["claim_id"])
        assert ratified["ratified"] is True
        submit_artifact(engine, TASK_ID, "impl-commits",
                        content_ref='["abc123"]', agent_id=worker_impl)
        checked = closecheck(engine, TASK_ID, _evidence(
            "make test", ["impl/fix.py"],
            "impl/fix.py", "def fix():\n    return True\n"))
        assert checked["passed"] is True
        slot = request_review(engine, TASK_ID, "code-review",
                              agent_id=plane_id,
                              base_commit="base000", head_commit="abc123")
        assert slot["actor"] == "review-subagent"
        recorded = record_review(engine, slot["review_id"], "PASS",
                                 [{"finding": "F1", "verdict": "FIX"}],
                                 agent_id=plane_id, run_id="full-run-1")
        assert recorded["verdict"] == "PASS"
        assert recorded["findings"][0]["author"] == "review-subagent:full-run-1"
        moved = transition(engine, TASK_ID, "code-review", agent_id=plane_id)
        assert moved["phase"] == "code-review"
        assert moved["status"] == "WAITING_FOR_REVIEW"

        # code-review: the review is the work; closecheck, move to fix.
        _work_phase(engine, TASK_ID, "code-review", worker_section, ["impl"],
                    _evidence("make review-check", ["impl/review-notes.md"],
                              "impl/review-notes.md", "review notes\n"))
        moved = transition(engine, TASK_ID, "fix", agent_id=plane_id)
        assert moved["phase"] == "fix" and moved["status"] == "IN_PROGRESS"

        # fix: fix commits, closecheck, move to unit-test (fix-routing has
        # no recorded check; the artifacts check is the gate).
        claim_result = claim(engine, TASK_ID, "fix", ["impl"],
                             "fix evidence", agent_id=worker_impl)
        assert claim_result["granted"] is True
        ratified = ratify(engine, claim_result["claim_id"])
        assert ratified["ratified"] is True
        submit_artifact(engine, TASK_ID, "fix-commits",
                        content_ref='["def456"]', agent_id=worker_impl)
        checked = closecheck(engine, TASK_ID, _evidence(
            "make fix-check", ["impl/fix2.py"],
            "impl/fix2.py", "def fix2():\n    return True\n"))
        assert checked["passed"] is True
        moved = transition(engine, TASK_ID, "unit-test", agent_id=plane_id)
        assert moved["phase"] == "unit-test" and moved["status"] == "IN_PROGRESS"

        # unit-test: TEST_ commits, closecheck, move to test-result-review
        # (WAITING_FOR_REVIEW in v2; bugfix v2 has this phase).
        claim_result = claim(engine, TASK_ID, "unit-test", ["tests"],
                             "unit-test evidence", agent_id=worker_impl)
        assert claim_result["granted"] is True
        ratified = ratify(engine, claim_result["claim_id"])
        assert ratified["ratified"] is True
        submit_artifact(engine, TASK_ID, "TEST_-commits",
                        content_ref='["def456"]', agent_id=worker_impl)
        checked = closecheck(engine, TASK_ID, _evidence(
            "pytest", ["tests/test_fix.py"],
            "tests/test_fix.py", "def test_fix():\n    assert True\n"))
        assert checked["passed"] is True
        moved = transition(engine, TASK_ID, "test-result-review",
                           agent_id=plane_id)
        assert moved["phase"] == "test-result-review"
        assert moved["status"] == "WAITING_FOR_REVIEW"

        # test-result-review: review PASS, closecheck, move to smoke-test.
        slot = request_review(engine, TASK_ID, "test-result-review",
                              agent_id=plane_id,
                              base_commit="abc123", head_commit="def456")
        recorded = record_review(engine, slot["review_id"], "PASS", [],
                                 agent_id=plane_id, run_id="full-run-2")
        assert recorded["verdict"] == "PASS"
        _work_phase(engine, TASK_ID, "test-result-review", worker_section,
                    ["tests"],
                    _evidence("make test-review-check",
                              ["tests/test_fix.py"],
                              "tests/test_fix.py",
                              "def test_fix():\n    assert True\n"))
        moved = transition(engine, TASK_ID, "smoke-test", agent_id=plane_id)
        assert moved["phase"] == "smoke-test" and moved["status"] == "IN_PROGRESS"

        # smoke-test: the human campaigns the smoke test; the worker runs
        # it, submits the evidence doc (the close product), and closecheck
        # verifies it. The manual-testing.md row is closed by a
        # test-result-review PASS stamped with the smoke-test phase — a
        # CAMPAIGN go-decision authorizes the run, never the close.
        _decide(engine, TASK_ID, "smoke-test-question", "CAMPAIGN")
        claim_result = claim(engine, TASK_ID, "smoke-test", ["docs"],
                             "smoke-test evidence", agent_id=worker_impl)
        assert claim_result["granted"] is True
        ratified = ratify(engine, claim_result["claim_id"])
        assert ratified["ratified"] is True
        submit_artifact(engine, TASK_ID, "manual-test-evidence.md",
                        content_ref="# smoke evidence\nthe login no longer 500s\n",
                        agent_id=worker_impl)
        checked = closecheck(engine, TASK_ID, _evidence("smoke-test run", []))
        assert checked["passed"] is True
        _decide(engine, TASK_ID, "test-result-review", "PASS")
        moved = transition(engine, TASK_ID, "final-review", agent_id=plane_id)
        assert moved["phase"] == "final-review"
        assert moved["status"] == "WAITING_FOR_REVIEW"

        # final-review: review PASS, closecheck, human-review PASS, DONE
        # (re-scope skipped: no scope drift).
        claim_result = claim(engine, TASK_ID, "final-review", ["docs"],
                             "final-review evidence", agent_id=worker_final)
        assert claim_result["granted"] is True
        ratified = ratify(engine, claim_result["claim_id"])
        assert ratified["ratified"] is True
        slot = request_review(engine, TASK_ID, "final-review",
                              agent_id=plane_id,
                              base_commit="abc123", head_commit="def456")
        recorded = record_review(engine, slot["review_id"], "PASS", [],
                                 agent_id=plane_id, run_id="full-run-3")
        assert recorded["verdict"] == "PASS"
        checked = closecheck(engine, TASK_ID, _evidence("make final-check", []))
        assert checked["passed"] is True
        _decide(engine, TASK_ID, "human-review", "PASS")
        moved = transition(engine, TASK_ID, "done", agent_id=plane_id)
        assert moved["phase"] == "done" and moved["status"] == "DONE"

        # delivery: pre-flight + cherry-pick, then delivery-approval, then
        # delivered.
        delivery = prepare_delivery(engine, TASK_ID, agent_id=plane_id)
        assert delivery["preflight"]["ok"] is True
        assert delivery["cherry_pick"] == ["abc123"]
        assert delivery["test_commits_excluded"] == ["def456"]
        moved = transition(engine, TASK_ID, "delivery-approval",
                           agent_id=plane_id)
        assert moved["phase"] == "delivery-approval" and moved["status"] == "DONE"
        _decide(engine, TASK_ID, "delivery-approval", "APPROVE")
        moved = transition(engine, TASK_ID, "delivered", agent_id=plane_id)
        assert moved["phase"] == "delivered" and moved["status"] == "DELIVERED"

        # The audit chain over the whole run verifies.
        chain = verify_chain(engine)
        assert chain["ok"] is True
    finally:
        _cleanup_task(engine, TASK_ID)
        engine.execute("DELETE FROM agents WHERE agent_id LIKE 'test:%'")
        engine.close()
