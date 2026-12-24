"""Phase 5 tests: human gates (fill_decision / release_decision), the board,
and the app-generated control-plane summary.

Needs a live Postgres (the local dev cluster, database `workflow`). Skipped
when the DB is unreachable — but Phase 5 is only verified when they run.

Scratch rows use task/agent ids prefixed `test-phase5-` and are deleted in
finally blocks, so the dev DB is left clean (the audit trail is append-only
by design and keeps its rows). The board test serves on 127.0.0.1:18791.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from workflow_app.board import BoardHandler
from workflow_app.config import Config, load_config
from workflow_app.db import connect
from workflow_app.human import fill_decision, pending_gates, release_decision
from workflow_app.mcp_server import _text
from workflow_app.plane import create_task, prepare_delivery, transition
from workflow_app.roles import RoleError, declare_role
from workflow_app.summary import compose_summary
from workflow_app.worker import ack_decision

PROJECT = "national-asset-income-db"
BOARD_PORT = 18791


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


def _plane(engine, pid: int) -> str:
    row = declare_role(engine, "plane", pid=pid, harness="test")
    return row["agent_id"]


def _worker(engine, pid: int, task_id: str | None = None) -> str:
    row = declare_role(engine, "worker", task_id=task_id, pid=pid, harness="test")
    return row["agent_id"]


def _make_task(engine, task_id: str, form_id: str = "bugfix") -> dict:
    _ensure_project(engine)
    return create_task(engine, form_id, f"test {task_id}", PROJECT, task_id=task_id)


def _decision(engine, decision_id: int) -> dict:
    row = engine.fetchone(
        "SELECT decision_id, task_id, gate, verdict, status FROM decisions "
        "WHERE decision_id = %s",
        (decision_id,),
    )
    assert row is not None
    return row


@requires_db
def test_fill_decision_records_held_and_notifies_the_worker() -> None:
    engine = connect(load_config().db_dsn)
    try:
        _make_task(engine, "test-phase5-fill")
        filled = fill_decision(engine, "test-phase5-fill", "charter-gate",
                               "proceed", decided_by="human")
        assert filled["status"] == "HELD"
        assert filled["gate"] == "charter-gate" and filled["verdict"] == "proceed"
        inbox = engine.fetchone(
            """SELECT status, body FROM inbox WHERE task_id = %s
               AND message_type = 'gate_decision'""",
            ("test-phase5-fill",),
        )
        assert inbox is not None and inbox["status"] == "HELD"
        assert json.loads(inbox["body"])["decision_id"] == filled["decision_id"]
    finally:
        _cleanup_task(engine, "test-phase5-fill")
        engine.close()


@requires_db
def test_fill_decision_validates_gate_and_verdict() -> None:
    engine = connect(load_config().db_dsn)
    try:
        _make_task(engine, "test-phase5-validate")
        with pytest.raises(ValueError, match="not declared"):
            fill_decision(engine, "test-phase5-validate", "no-such-gate", "PASS")
        with pytest.raises(ValueError, match="declares verdicts"):
            fill_decision(engine, "test-phase5-validate", "charter-gate", "PASS")
        with pytest.raises(ValueError, match="must be WAIVE"):
            fill_decision(engine, "test-phase5-validate", "waive:1:F1", "PASS")
        with pytest.raises(ValueError, match="no such review slot"):
            fill_decision(engine, "test-phase5-validate", "waive:999999:F1", "WAIVE")
        worker_id = _worker(engine, pid=959001, task_id="test-phase5-validate")
        with pytest.raises(RoleError, match="may not call this tool"):
            fill_decision(engine, "test-phase5-validate", "charter-gate",
                          "proceed", agent_id=worker_id)
    finally:
        _cleanup_task(engine, "test-phase5-validate")
        engine.execute("DELETE FROM agents WHERE agent_id LIKE 'test:%'")
        engine.close()


@requires_db
def test_release_opens_the_gate_and_ack_consumes_it() -> None:
    engine = connect(load_config().db_dsn)
    try:
        _make_task(engine, "test-phase5-release")
        engine.execute(
            """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref)
               VALUES (%s, 'brief-impl.md', 'charter', 'document', true, '')""",
            ("test-phase5-release",),
        )
        filled = fill_decision(engine, "test-phase5-release", "charter-gate", "proceed")
        # A HELD decision does not satisfy the gate.
        with pytest.raises(ValueError, match="no RELEASED decision"):
            transition(engine, "test-phase5-release", "impl")
        released = release_decision(engine, filled["decision_id"])
        assert released["status"] == "RELEASED"
        inbox = engine.fetchone(
            "SELECT inbox_id, status FROM inbox WHERE task_id = %s "
            "AND message_type = 'gate_decision'",
            ("test-phase5-release",),
        )
        assert inbox is not None and inbox["status"] == "RELEASED"
        # Releasing twice is refused.
        with pytest.raises(ValueError, match="not HELD"):
            release_decision(engine, filled["decision_id"])
        # The gate now opens; the worker acks the decision to CONSUMED.
        moved = transition(engine, "test-phase5-release", "impl")
        assert moved["phase"] == "impl" and moved["status"] == "IN_PROGRESS"
        worker_id = _worker(engine, pid=959002, task_id="test-phase5-release")
        acked = ack_decision(engine, inbox["inbox_id"], agent_id=worker_id)
        assert acked["status"] == "CONSUMED"
        assert _decision(engine, filled["decision_id"])["status"] == "CONSUMED"
    finally:
        _cleanup_task(engine, "test-phase5-release")
        engine.execute("DELETE FROM agents WHERE agent_id LIKE 'test:%'")
        engine.close()


@requires_db
def test_release_refuses_expired_superseded_and_terminal() -> None:
    engine = connect(load_config().db_dsn)
    try:
        _make_task(engine, "test-phase5-refusals")
        # Expired: filled with an expiry in the past.
        expired = fill_decision(engine, "test-phase5-refusals", "charter-gate",
                                "proceed", expires_at="2020-01-01T00:00:00+00:00")
        with pytest.raises(ValueError, match="expired"):
            release_decision(engine, expired["decision_id"])
        # Superseded: a newer decision for the same task + gate.
        old = fill_decision(engine, "test-phase5-refusals", "charter-gate", "proceed")
        new = fill_decision(engine, "test-phase5-refusals", "charter-gate", "proceed")
        with pytest.raises(ValueError, match="superseded"):
            release_decision(engine, old["decision_id"])
        released = release_decision(engine, new["decision_id"])
        assert released["status"] == "RELEASED"
        # Terminal: cancel the task (human-order only), then a decision
        # for it is not releasable.
        transition(engine, "test-phase5-refusals", to_status="CANCEL",
                   evidence="human: drop it", human_order=True)
        late = fill_decision(engine, "test-phase5-refusals", "charter-gate", "proceed")
        with pytest.raises(ValueError, match="terminal"):
            release_decision(engine, late["decision_id"])
        # Unknown decision.
        with pytest.raises(ValueError, match="no such decision"):
            release_decision(engine, 999999999)
    finally:
        _cleanup_task(engine, "test-phase5-refusals")
        engine.close()


@requires_db
def test_fill_and_release_in_one_step_is_the_board_submit() -> None:
    engine = connect(load_config().db_dsn)
    try:
        _make_task(engine, "test-phase5-submit")
        filled = fill_decision(engine, "test-phase5-submit", "charter-gate",
                               "proceed", release=True)
        assert filled["status"] == "RELEASED"
        inbox = engine.fetchone(
            "SELECT status FROM inbox WHERE task_id = %s AND message_type = 'gate_decision'",
            ("test-phase5-submit",),
        )
        assert inbox is not None and inbox["status"] == "RELEASED"
    finally:
        _cleanup_task(engine, "test-phase5-submit")
        engine.close()


@requires_db
def test_defer_waiver_covers_the_finding_for_delivery() -> None:
    engine = connect(load_config().db_dsn)
    try:
        _make_task(engine, "test-phase5-waiver")
        engine.execute(
            "UPDATE tasks SET status = 'DONE', phase = 'done' WHERE task_id = %s",
            ("test-phase5-waiver",),
        )
        fill_decision(engine, "test-phase5-waiver", "human-review", "PASS",
                      release=True)
        engine.execute(
            """INSERT INTO artifacts (task_id, name, phase, kind, required, content_ref)
               VALUES (%s, 'impl-commits', 'impl', 'document', true, %s),
                      (%s, 'TEST_-commits', 'unit-test', 'document', true, %s)""",
            ("test-phase5-waiver", '["abc123", "def456"]',
             "test-phase5-waiver", '["def456"]'),
        )
        engine.execute(
            """INSERT INTO reviews (task_id, phase, reviewer, verdict, findings)
               VALUES (%s, 'code-review', 'test:959003', 'FAIL',
                       '[{"finding": "F1", "verdict": "DEFER"}]')""",
            ("test-phase5-waiver",),
        )
        review = engine.fetchone(
            "SELECT review_id FROM reviews WHERE task_id = %s",
            ("test-phase5-waiver",),
        )
        with pytest.raises(ValueError, match="deferred item"):
            prepare_delivery(engine, "test-phase5-waiver")
        # A HELD waiver does not cover it.
        waiver = fill_decision(engine, "test-phase5-waiver",
                               f"waive:{review['review_id']}:F1", "WAIVE")
        with pytest.raises(ValueError, match="deferred item"):
            prepare_delivery(engine, "test-phase5-waiver")
        release_decision(engine, waiver["decision_id"])
        result = prepare_delivery(engine, "test-phase5-waiver")
        assert result["preflight"]["ok"] is True
        assert result["cherry_pick"] == ["abc123"]
        assert result["preflight"]["deferred_waived"][0]["finding_ref"] == "F1"
    finally:
        _cleanup_task(engine, "test-phase5-waiver")
        engine.close()


@requires_db
def test_pending_gates_lists_held_decisions() -> None:
    engine = connect(load_config().db_dsn)
    try:
        _make_task(engine, "test-phase5-gates")
        fill_decision(engine, "test-phase5-gates", "charter-gate", "proceed")
        gates = pending_gates(engine)
        mine = [row for row in gates if row["task_id"] == "test-phase5-gates"]
        assert len(mine) == 1
        assert mine[0]["gate"] == "charter-gate" and mine[0]["status"] == "HELD"
        assert mine[0]["task_phase"] == "intake"  # bugfix v2 first phase
        released = [row for row in pending_gates(engine, task_id="test-phase5-gates")]
        assert len(released) == 1
        release_decision(engine, mine[0]["decision_id"])
        assert pending_gates(engine, task_id="test-phase5-gates") == []
    finally:
        _cleanup_task(engine, "test-phase5-gates")
        engine.close()


@requires_db
def test_summary_composes_from_the_db() -> None:
    engine = connect(load_config().db_dsn)
    try:
        _make_task(engine, "test-phase5-summary")
        from workflow_app.worker import ask_qa, log_work

        worker_id = _worker(engine, pid=959004, task_id="test-phase5-summary")
        log_work(engine, "test-phase5-summary", "read the code", agent_id=worker_id)
        ask_qa(engine, "test-phase5-summary", "where is the login?", agent_id=worker_id,
               human_trigger="human-only-info")
        summary = compose_summary(engine)
        mine = next(row for row in summary if row["task_id"] == "test-phase5-summary")
        assert mine["purpose"] == "test test-phase5-summary"
        assert mine["status"] == "PLANNED" and mine["phase"] == "intake"
        assert mine["blocker"] is not None
        assert mine["blocker"]["kind"] == "open_question"
        assert "login" in mine["blocker"]["text"]
        assert mine["next_action"] == "move to phase 'charter'"
        assert mine["report_link"] == "/tasks/test-phase5-summary"
        assert "review_trace" not in mine  # only at IN_REVIEW
        # Form v2 review phases are WAITING_FOR_REVIEW, not IN_REVIEW; the
        # summary's review trace is still IN_REVIEW-only in src, so a v2
        # code-review task carries no trace yet (src gap, flagged).
        engine.execute(
            "UPDATE tasks SET status = 'WAITING_FOR_REVIEW', "
            "phase = 'code-review' WHERE task_id = %s",
            ("test-phase5-summary",),
        )
        summary = compose_summary(engine)
        mine = next(row for row in summary if row["task_id"] == "test-phase5-summary")
        assert mine["status"] == "WAITING_FOR_REVIEW"
        assert mine["phase"] == "code-review"
        assert "review_trace" in mine
    finally:
        _cleanup_task(engine, "test-phase5-summary")
        engine.execute("DELETE FROM agents WHERE agent_id LIKE 'test:%'")
        engine.close()


@requires_db
def test_text_normalisation_for_json_looking_strings() -> None:
    # The MCP SDK quirk (Phase 4): a JSON-looking string is pre-parsed into
    # a list/dict for any field whose annotation is not exactly `str`.
    # _text normalises it back to the JSON string the tool takes.
    assert _text(None) is None
    assert _text("plain") == "plain"
    assert _text('["abc123"]') == '["abc123"]'
    assert _text(["abc123"]) == '["abc123"]'
    assert _text({"a": 1}) == '{"a": 1}'


@requires_db
def test_board_serves_pages_and_the_submit_releases() -> None:
    engine = connect(load_config().db_dsn)
    # The board must read the DB the test is using, not the Config default
    # (the live dev DB): on a scratch DB (the selftest run) the default
    # points elsewhere and the board page comes up empty.
    loaded = load_config()
    cfg = Config(board_port=BOARD_PORT, db_dsn=loaded.db_dsn, run_dir=loaded.run_dir)
    BoardHandler.config = cfg
    server = ThreadingHTTPServer(("127.0.0.1", BOARD_PORT), BoardHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    try:
        _make_task(engine, "test-phase5-board")
        thread.start()

        def get(path: str) -> str:
            with urllib.request.urlopen(f"http://127.0.0.1:{BOARD_PORT}{path}") as resp:
                return resp.read().decode("utf-8")

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None  # do not follow; the caller reads the Location header

        _opener = urllib.request.build_opener(_NoRedirect)

        def post(path: str, fields: dict[str, str]) -> str:
            data = urllib.parse.urlencode(fields).encode("utf-8")
            request = urllib.request.Request(
                f"http://127.0.0.1:{BOARD_PORT}{path}", data=data, method="POST")
            try:
                with _opener.open(request) as resp:
                    return resp.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                if exc.code in (303,):
                    return exc.headers.get("Location", "")
                raise

        assert "test-phase5-board" in get("/")
        assert "Living workers" in get("/")
        detail = get("/tasks/test-phase5-board")
        assert "charter-gate" in detail and "Gate form" in detail
        assert "<h2>Artifacts</h2>" in detail  # collapsed list, modal on click (v7.0.4)
        assert "Audit trail" in detail
        assert "test-phase5-board" in get("/decisions") or "No gates" in get("/decisions")
        assert "Project health" in get("/summary")  # Summary redesign fix round 5
        assert "Tasks by status" in get("/status")
        # The gate form Submit: fill + release in one step.
        location = post("/decisions", {
            "task_id": "test-phase5-board", "gate": "charter-gate",
            "verdict": "proceed", "decided_by": "human",
        })
        assert location == "/tasks/test-phase5-board"
        row = engine.fetchone(
            "SELECT status FROM decisions WHERE task_id = %s AND gate = 'charter-gate'",
            ("test-phase5-board",),
        )
        assert row is not None and row["status"] == "RELEASED"
        # The release action on a HELD decision.
        filled = fill_decision(engine, "test-phase5-board", "charter-gate", "proceed")
        post(f"/decisions/{filled['decision_id']}/release", {})
        row = engine.fetchone(
            "SELECT status FROM decisions WHERE decision_id = %s",
            (filled["decision_id"],),
        )
        assert row["status"] == "RELEASED"
    finally:
        server.shutdown()
        server.server_close()
        _cleanup_task(engine, "test-phase5-board")
        engine.close()
