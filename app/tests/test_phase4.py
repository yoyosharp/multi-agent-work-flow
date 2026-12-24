"""Phase 4 tests: worker tools (claim, submit_artifact, log_work,
send_inbox, ask_qa, record_review, heartbeat, liveness, ack_decision).

Needs a live Postgres (the local dev cluster, database `workflow`). Skipped
when the DB is unreachable — but Phase 4 is only verified when they run.

Scratch rows use task/agent ids prefixed `test-phase4-` and are deleted in
finally blocks, so the dev DB is left clean (the audit trail is append-only
by design and keeps its rows).

The full task run to DONE is verified separately in test_full_run.py
(decisions #14/#15 unblocked transition and closecheck); each tool here
is verified individually.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.plane import create_task, request_review
from workflow_app.roles import RoleError, declare_role
from workflow_app.worker import (
    ack_decision,
    ask_qa,
    claim,
    heartbeat,
    liveness,
    log_work,
    record_review,
    resolve_artifact_ref,
    send_inbox,
    submit_artifact,
)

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
           VALUES (%s, %s, %s, 0, %s, %s, %s)""",
        (task_id, PROJECT, form_id, status, phase, goal),
    )


def _cleanup_task(engine, task_id: str) -> None:
    for table in ("claims", "notices", "inbox", "qa", "reviews", "worklog",
                  "artifacts", "decisions", "metrics"):
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


def _cleanup_agent(engine, agent_id: str) -> None:
    engine.execute("DELETE FROM agents WHERE agent_id = %s", (agent_id,))


def _worker(engine, pid: int, task_id: str | None = None) -> str:
    row = declare_role(engine, "worker", task_id=task_id, pid=pid, harness="test")
    return row["agent_id"]


def _plane(engine, pid: int) -> str:
    row = declare_role(engine, "plane", pid=pid, harness="test", project_id=PROJECT)
    return row["agent_id"]


def _claim_charter(engine, task_id: str, worker_id: str, tokens=None) -> dict:
    return claim(engine, task_id, "charter", tokens or ["impl"],
                 "charter evidence", agent_id=worker_id)


# ---------------------------------------------------------------------------
# claim
# ---------------------------------------------------------------------------


@requires_db
def test_claim_grants_declared():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-claim-1"
    worker_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _worker(engine, 99101, task_id)
        result = _claim_charter(engine, task_id, worker_id)
        assert result["granted"] is True
        assert result["status"] == "DECLARED"
        assert result["worker_id"] == worker_id
        assert result["resource_tokens"] == ["impl"]
    finally:
        _cleanup_task(engine, task_id)
        if worker_id:
            _cleanup_agent(engine, worker_id)
        engine.close()


@requires_db
def test_claim_denied_on_conflict_records_denied_row():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-claim-2"
    worker_a = worker_b = None
    try:
        _insert_task(engine, task_id)
        worker_a = _worker(engine, 99102, task_id)
        worker_b = _worker(engine, 99103, task_id)
        first = _claim_charter(engine, task_id, worker_a)
        assert first["granted"] is True
        second = _claim_charter(engine, task_id, worker_b)
        assert second["granted"] is False
        assert second["status"] == "DENIED"
        assert "already holds" in second["reason"]
        # The holding claim is untouched.
        holding = engine.fetchone(
            "SELECT status FROM claims WHERE claim_id = %s", (first["claim_id"],)
        )
        assert holding["status"] == "DECLARED"
    finally:
        _cleanup_task(engine, task_id)
        for agent_id in (worker_a, worker_b):
            if agent_id:
                _cleanup_agent(engine, agent_id)
        engine.close()


@requires_db
def test_claim_refuses_wrong_phase_and_empty_evidence():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-claim-3"
    worker_id = None
    try:
        _insert_task(engine, task_id)  # phase charter
        worker_id = _worker(engine, 99104, task_id)
        with pytest.raises(ValueError, match="not 'impl'"):
            claim(engine, task_id, "impl", ["impl"], "evidence", agent_id=worker_id)
        # Empty tokens no longer refuse (fix round 2): the app defaults
        # to a task token so a correct claim cannot deadlock on tokens.
        defaulted = claim(engine, task_id, "charter", [], "evidence",
                          agent_id=worker_id)
        assert defaulted["granted"] is True
        assert defaulted["resource_tokens"] == [f"task:{task_id}"]
        assert defaulted["resource_tokens_defaulted"] is True
        with pytest.raises(ValueError, match="reason"):
            claim(engine, task_id, "charter", ["impl"], "  ", agent_id=worker_id)
        with pytest.raises(ValueError, match="not in form"):
            claim(engine, task_id, "no-such-phase", ["impl"], "evidence",
                  agent_id=worker_id)
    finally:
        _cleanup_task(engine, task_id)
        if worker_id:
            _cleanup_agent(engine, worker_id)
        engine.close()


@requires_db
def test_claim_refuses_plane_caller():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-claim-4"
    try:
        _insert_task(engine, task_id)
        # No agent_id: an unclaimed session counts as the plane.
        with pytest.raises(RoleError, match="may not call this tool"):
            claim(engine, task_id, "charter", ["impl"], "evidence", agent_id=None)
    finally:
        _cleanup_task(engine, task_id)
        engine.close()


# ---------------------------------------------------------------------------
# submit_artifact
# ---------------------------------------------------------------------------


@requires_db
def test_submit_artifact_records_document_and_upserts():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-artifact-1"
    worker_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _worker(engine, 99105, task_id)
        _claim_charter(engine, task_id, worker_id)
        row = submit_artifact(engine, task_id, "brief-impl.md",
                              content_ref="# brief\nv1", agent_id=worker_id)
        assert row["name"] == "brief-impl.md"
        assert row["phase"] == "charter"
        assert row["kind"] == "document"
        assert row["required"] is True
        again = submit_artifact(engine, task_id, "brief-impl.md",
                                content_ref="# brief\nv2", agent_id=worker_id)
        assert again["artifact_id"] == row["artifact_id"]
        assert again["content_ref"] == "# brief\nv2"
        # File-path refs are refused inline-only (2026-12-24).
        with pytest.raises(ValueError, match="inline only"):
            submit_artifact(engine, task_id, "brief-impl.md",
                            content_ref="/tmp/brief-impl.md", agent_id=worker_id)
        count = engine.fetchone(
            "SELECT COUNT(*) AS n FROM artifacts WHERE task_id = %s AND name = %s",
            (task_id, "brief-impl.md"),
        )
        assert count["n"] == 1
    finally:
        _cleanup_task(engine, task_id)
        if worker_id:
            _cleanup_agent(engine, worker_id)
        engine.close()


@requires_db
def test_submit_artifact_validates_commit_lists():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-artifact-2"
    worker_id = None
    try:
        _insert_task(engine, task_id, phase="impl")
        worker_id = _worker(engine, 99106, task_id)
        claim(engine, task_id, "impl", ["impl"], "impl evidence", agent_id=worker_id)
        with pytest.raises(ValueError, match="JSON array of commit SHAs"):
            submit_artifact(engine, task_id, "impl-commits",
                            content_ref="not-json", agent_id=worker_id)
        row = submit_artifact(engine, task_id, "impl-commits",
                              content_ref=json.dumps(["abc123", "def456"]),
                              agent_id=worker_id)
        assert json.loads(row["content_ref"]) == ["abc123", "def456"]
    finally:
        _cleanup_task(engine, task_id)
        if worker_id:
            _cleanup_agent(engine, worker_id)
        engine.close()


@requires_db
def test_submit_artifact_content_ref_resolves_across_nodes(tmp_path: Path) -> None:
    """Inline-only (2026-12-24): file-path refs (repo-relative or
    absolute, inside or outside the repo) are refused by name; the
    document text itself is stored, so it resolves on every node."""
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-artifact-8"
    worker_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _worker(engine, 99122, task_id)
        _claim_charter(engine, task_id, worker_id)
        for ref in ("brief-impl.md", ".history/x/brief-impl.md",
                    str(tmp_path / "brief-impl.md")):
            with pytest.raises(ValueError, match="inline only"):
                submit_artifact(engine, task_id, "brief-impl.md",
                                content_ref=ref, agent_id=worker_id)
        row = submit_artifact(engine, task_id, "brief-impl.md",
                              content_ref="# impl\nbody", agent_id=worker_id)
        assert row["content_ref"] == "# impl\nbody"
    finally:
        _cleanup_task(engine, task_id)
        if worker_id:
            _cleanup_agent(engine, worker_id)
        engine.close()


@requires_db
def test_submit_artifact_refuses_row_kind_undeclared_and_unclaimed():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-artifact-3"
    worker_id = other_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _worker(engine, 99107, task_id)
        other_id = _worker(engine, 99108, task_id)
        _claim_charter(engine, task_id, worker_id)
        with pytest.raises(ValueError, match="ask_qa"):
            submit_artifact(engine, task_id, "qa.md",
                            content_ref="x", agent_id=worker_id)
        with pytest.raises(ValueError, match="not declared"):
            submit_artifact(engine, task_id, "nope.md",
                            content_ref="x", agent_id=worker_id)
        with pytest.raises(ValueError, match="no holding claim"):
            submit_artifact(engine, task_id, "brief-impl.md",
                            content_ref="# x\ny", agent_id=other_id)
        with pytest.raises(ValueError, match="belongs to phase"):
            submit_artifact(engine, task_id, "brief-impl.md", phase="impl",
                            content_ref="x", agent_id=worker_id)
    finally:
        _cleanup_task(engine, task_id)
        for agent_id in (worker_id, other_id):
            if agent_id:
                _cleanup_agent(engine, agent_id)
        engine.close()


# ---------------------------------------------------------------------------
# log_work / send_inbox / ask_qa
# ---------------------------------------------------------------------------


@requires_db
def test_log_work_appends_and_is_the_liveness_signal():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-worklog-1"
    worker_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _worker(engine, 99109, task_id)
        row = log_work(engine, task_id, "read the charter, started the fix",
                       agent_id=worker_id)
        assert row["entry"] == "read the charter, started the fix"
        assert row["agent_id"] == worker_id
        with pytest.raises(ValueError, match="non-empty"):
            log_work(engine, task_id, "  ", agent_id=worker_id)
        with pytest.raises(RoleError, match="may not call this tool"):
            log_work(engine, task_id, "x", agent_id=None)
    finally:
        _cleanup_task(engine, task_id)
        if worker_id:
            _cleanup_agent(engine, worker_id)
        engine.close()


@requires_db
def test_send_inbox_creates_held_entry():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-inbox-1"
    worker_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _worker(engine, 99110, task_id)
        row = send_inbox(engine, task_id, "plane", "work_report",
                         {"summary": "impl done"}, agent_id=worker_id)
        assert row["status"] == "HELD"
        assert row["sender"] == worker_id
        assert row["recipient_role"] == "plane"
        assert row["body"] == {"summary": "impl done"}
        with pytest.raises(RoleError, match="unknown recipient role"):
            send_inbox(engine, task_id, "nope", "x", {}, agent_id=worker_id)
        with pytest.raises(ValueError, match="JSON object"):
            send_inbox(engine, task_id, "plane", "x", ["not", "a", "dict"],
                       agent_id=worker_id)
    finally:
        _cleanup_task(engine, task_id)
        if worker_id:
            _cleanup_agent(engine, worker_id)
        engine.close()


@requires_db
def test_ask_qa_creates_open_question():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-qa-1"
    worker_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _worker(engine, 99111, task_id)
        row = ask_qa(engine, task_id, "is the 401 the right status here?",
                     agent_id=worker_id)
        assert row["status"] == "OPEN"
        assert row["answer"] is None
        assert row["question"] == "is the 401 the right status here?"
        with pytest.raises(ValueError, match="non-empty"):
            ask_qa(engine, task_id, "  ", agent_id=worker_id)
    finally:
        _cleanup_task(engine, task_id)
        if worker_id:
            _cleanup_agent(engine, worker_id)
        engine.close()


# ---------------------------------------------------------------------------
# record_review
# ---------------------------------------------------------------------------


@requires_db
def test_record_review_records_verdict_and_notifies_plane():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-review-1"
    plane_id = worker_id = None
    try:
        _insert_task(engine, task_id)
        plane_id = _plane(engine, 99112)
        worker_id = _worker(engine, 99113, task_id)
        # There is no reviewer role to declare.
        with pytest.raises(RoleError, match="review-subagent"):
            declare_role(engine, "reviewer", pid=99116, harness="test",
                         task_id=task_id)
        slot = request_review(engine, task_id, "section-3-1", agent_id=plane_id,
                              base_commit="aaa111", head_commit="bbb222")
        assert slot["actor"] == "review-subagent"
        # A worker recording is the wrong seat: record_review is plane-called.
        with pytest.raises(RoleError):
            record_review(engine, slot["review_id"], "PASS", [],
                          agent_id=worker_id, run_id="phase4-run")
        row = record_review(engine, slot["review_id"], "PASS",
                            [{"finding": "F1", "verdict": "FIX"}],
                            agent_id=plane_id, run_id="phase4-run")
        assert row["verdict"] == "PASS"
        assert row["findings"] == [{"finding": "F1", "verdict": "FIX",
                                     "author": "review-subagent:phase4-run",
                                     "filled_by": None}]
        assert row["filled_by"] == plane_id
        notice = engine.fetchone(
            """SELECT notice_type, recipient_role, body FROM notices
               WHERE task_id = %s AND notice_type = 'review_recorded'
                 AND recipient_role = 'plane'""",
            (task_id,),
        )
        assert notice is not None
        body = json.loads(notice["body"])
        assert body["recorder"] == plane_id and body["run_id"] == "phase4-run"
        assert body["actor"] == "review-subagent"
        with pytest.raises(ValueError, match="already recorded"):
            record_review(engine, slot["review_id"], "FAIL",
                          agent_id=plane_id, run_id="phase4-run-2")
    finally:
        _cleanup_task(engine, task_id)
        for agent_id in (plane_id, worker_id):
            if agent_id:
                _cleanup_agent(engine, agent_id)
        engine.close()


@requires_db
def test_record_review_refuses_bad_verdict_and_findings():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-review-2"
    plane_id = worker_id = None
    try:
        _insert_task(engine, task_id)
        plane_id = _plane(engine, 99114)
        worker_id = _worker(engine, 99115, task_id)
        slot = request_review(engine, task_id, "section-3-1", agent_id=plane_id,
                              base_commit="aaa111", head_commit="bbb222")
        with pytest.raises(ValueError, match="verdict must be one of"):
            record_review(engine, slot["review_id"], "MAYBE",
                          agent_id=plane_id, run_id="phase4-bad")
        with pytest.raises(ValueError, match="list of objects"):
            record_review(engine, slot["review_id"], "PASS",
                          findings=["not-a-dict"],
                          agent_id=plane_id, run_id="phase4-bad")
        with pytest.raises(ValueError, match="no such review slot"):
            record_review(engine, 999999999, "PASS",
                          agent_id=plane_id, run_id="phase4-bad")
        # The worker seat is refused before any verdict validation lands.
        with pytest.raises(RoleError):
            record_review(engine, slot["review_id"], "PASS",
                          agent_id=worker_id, run_id="phase4-bad")
    finally:
        _cleanup_task(engine, task_id)
        for agent_id in (plane_id, worker_id):
            if agent_id:
                _cleanup_agent(engine, agent_id)
        engine.close()


# ---------------------------------------------------------------------------
# heartbeat / liveness
# ---------------------------------------------------------------------------


@requires_db
def test_heartbeat_updates_and_refuses_unknown_agent():
    engine = connect(load_config().db_dsn)
    worker_id = None
    try:
        worker_id = _worker(engine, 99116)
        engine.execute(
            "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
            (now_epoch() - 2 * 3600, worker_id),
        )
        row = heartbeat(engine, agent_id=worker_id)
        assert row["agent_id"] == worker_id
        age = engine.fetchone(
            "SELECT %s - last_heartbeat AS s FROM agents WHERE agent_id = %s",
            (now_epoch(), worker_id),
        )
        assert age["s"] < 60
        with pytest.raises(ValueError, match="no such agent"):
            heartbeat(engine, agent_id="test:no-such-agent")
        with pytest.raises(ValueError, match="register first"):
            heartbeat(engine, agent_id=None)
    finally:
        if worker_id:
            _cleanup_agent(engine, worker_id)
        engine.close()


@requires_db
def test_liveness_two_signals():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-liveness-1"
    worker_id = stale_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _worker(engine, 99117, task_id)
        log_work(engine, task_id, "working", agent_id=worker_id)
        # Heartbeat fresh, worklog fresh -> live.
        result = liveness(engine, agent_id=worker_id, caller_id=worker_id)
        assert len(result["agents"]) == 1
        entry = result["agents"][0]
        assert entry["live"] is True
        assert entry["heartbeat_age_minutes"] is not None
        assert entry["worklog_age_minutes"] is not None
        assert entry["worklog_age_minutes"] < 1
        # A stale agent: heartbeat 2h old, no worklog -> not live.
        stale_id = _worker(engine, 99118, task_id)
        engine.execute(
            "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
            (now_epoch() - 2 * 3600, stale_id),
        )
        result = liveness(engine, agent_id=stale_id, caller_id=worker_id)
        assert result["agents"][0]["live"] is False
        # Worklog alone keeps an agent live (heartbeat stale, worklog fresh).
        log_work(engine, task_id, "still working", agent_id=stale_id)
        result = liveness(engine, agent_id=stale_id, caller_id=worker_id)
        assert result["agents"][0]["live"] is True
        # By task: both agents on the task are listed.
        result = liveness(engine, task_id=task_id, caller_id=worker_id)
        assert {a["agent_id"] for a in result["agents"]} == {worker_id, stale_id}
        # A plane caller may check liveness; a missing agent refuses.
        plane_id = _plane(engine, 99119)
        try:
            result = liveness(engine, agent_id=worker_id, caller_id=plane_id)
            assert result["agents"][0]["live"] is True
        finally:
            _cleanup_agent(engine, plane_id)
        with pytest.raises(ValueError, match="no such agent"):
            liveness(engine, agent_id="test:no-such-agent", caller_id=worker_id)
    finally:
        _cleanup_task(engine, task_id)
        for agent_id in (worker_id, stale_id):
            if agent_id:
                _cleanup_agent(engine, agent_id)
        engine.close()


# ---------------------------------------------------------------------------
# ack_decision
# ---------------------------------------------------------------------------


@requires_db
def test_ack_decision_consumes_released_entry():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-ack-1"
    worker_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _worker(engine, 99120, task_id)
        sent = send_inbox(engine, task_id, "worker", "decision",
                          {"gate": "manual-test-question", "verdict": "PASS"},
                          agent_id=worker_id)
        assert sent["status"] == "HELD"
        # Plain message (no decision_id): ack directly from HELD
        # (fix round 4 — the release machine is for gate decisions).
        row = ack_decision(engine, sent["inbox_id"], agent_id=worker_id)
        assert row["status"] == "CONSUMED"
        with pytest.raises(ValueError, match="already CONSUMED"):
            ack_decision(engine, sent["inbox_id"], agent_id=worker_id)
        with pytest.raises(ValueError, match="no such inbox entry"):
            ack_decision(engine, 999999999, agent_id=worker_id)
    finally:
        _cleanup_task(engine, task_id)
        if worker_id:
            _cleanup_agent(engine, worker_id)
        engine.close()


@requires_db
def test_ack_decision_refuses_wrong_role():
    engine = connect(load_config().db_dsn)
    task_id = "test-phase4-ack-2"
    worker_id = None
    try:
        _insert_task(engine, task_id)
        worker_id = _worker(engine, 99121, task_id)
        sent = send_inbox(engine, task_id, "plane", "decision",
                          {"gate": "x"}, agent_id=worker_id)
        engine.execute(
            "UPDATE inbox SET status = 'RELEASED' WHERE inbox_id = %s",
            (sent["inbox_id"],),
        )
        with pytest.raises(ValueError, match="addressed to 'plane'.*only the addressed role"):
            ack_decision(engine, sent["inbox_id"], agent_id=worker_id)
        # The addressed role (plane, derived when agent_id is omitted) acks it.
        row = ack_decision(engine, sent["inbox_id"])
        assert row["status"] == "CONSUMED"
    finally:
        _cleanup_task(engine, task_id)
        if worker_id:
            _cleanup_agent(engine, worker_id)
        engine.close()
