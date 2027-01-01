"""Parity: BFF command routes vs Phase 1 command services (legacy board path).

Mỗi kịch bản dựng hai task giống hệt nhau (chỉ khác id): một bên chạy qua
POST /api/board/v1 (BFF), bên kia gọi thẳng ``board_views.commands`` với
``human_caller(node_id=NODE)`` — đúng đường board SSR cũ. Sau đó so sánh
toàn bộ hiệu ứng DB: audit_trail, slot_resolutions, qa, decisions, reviews,
inbox, notices, claims, tasks, pending_items, nodes. Bỏ qua id tự tăng và
timestamp; chuẩn hoá id trong thông điệp/body.
"""

from __future__ import annotations

import json
import re

import pytest

pytest.importorskip("fastapi")

from bff_test_support import (  # noqa: E402
    NODE,
    PREFIX,
    PROJECT,
    build_server,
    cleanup_test_data,
    http_request,
    requires_db,
    seed_fixture,
)
from workflow_app import board_views as bv  # noqa: E402
from workflow_app.board_views.context import human_caller  # noqa: E402
from workflow_app.config import load_config  # noqa: E402
from workflow_app.db import connect, now_epoch  # noqa: E402
from workflow_app.human import fill_decision  # noqa: E402
from workflow_app.pause import set_node_paused  # noqa: E402
from workflow_app.pending import add_pending  # noqa: E402
from workflow_app.plane import create_task  # noqa: E402
from workflow_app.roles import declare_role  # noqa: E402
from workflow_app.worker import ask_qa  # noqa: E402

BASE = "/api/board/v1"
TASK_TABLES = (
    "slot_resolutions",
    "slot_attempts",
    "qa",
    "inbox",
    "notices",
    "worklog",
    "decisions",
    "claims",
    "artifacts",
    "reviews",
)
_DIGITS = re.compile(r"\d+")
_AGENT = re.compile(r"codex:\d+")


def _csrf(port: int) -> tuple[str, str]:
    boot = http_request(port, f"{BASE}/bootstrap")
    assert boot.status == 200, boot.text[:300]
    token = boot.json()["csrf_token"]
    return token, f"board_csrf={token}"


def post(port: int, path: str, body: dict | None = None):
    token, cookie = _csrf(port)
    headers = {
        "Cookie": cookie,
        "X-Board-CSRF": token,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = json.dumps(body if body is not None else {}).encode("utf-8")
    return http_request(port, path, method="POST", headers=headers, body=payload)


def _ok(result) -> dict:
    assert result.status == 200, (result.status, result.text[:400])
    return result.json()


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    eng = connect(load_config().db_dsn)
    tmp = tmp_path_factory.mktemp("bff-parity")
    try:
        seed_fixture(eng, tmp)
        srv = build_server(tmp)
        try:
            yield {"engine": eng, "port": srv.port}
        finally:
            srv.close()
    finally:
        cleanup_test_data(eng)
        eng.close()


def _new_task(
    engine, suffix: str, *, phase: str = "plan", status: str = "IN_PROGRESS"
) -> str:
    task_id = PREFIX + suffix
    create_task(engine, "feature", "parity task", PROJECT, task_id=task_id)
    engine.execute(
        "UPDATE tasks SET phase = %s, status = %s WHERE task_id = %s",
        (phase, status, task_id),
    )
    return task_id


def _drop_task(engine, task_id: str) -> None:
    for table in TASK_TABLES:
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


def _base(engine, table: str, id_col: str, id_value: int) -> int:
    row = engine.fetchone(
        f"SELECT updated_at FROM {table} WHERE {id_col} = %s", (id_value,)
    )
    return int(row["updated_at"] or 0)


def _marker(engine) -> int:
    row = engine.fetchone("SELECT COALESCE(MAX(audit_id), 0) AS m FROM audit_trail")
    return int(next(iter(row.values())) or 0)


_ID_KEYS = frozenset({
    "qa_id", "decision_id", "review_id", "pending_id", "notice_id",
    "claim_id", "promoted_task_id", "duplicate_of",
})
_SLOT_ACTION = re.compile(r"^(slot:[QFD])\d+(_\d+)?(:.*)$")
_WAIVE_GATE = re.compile(r"^(waive:)\d+(:.*)$")


def _norm_text(value: str | None, task_id: str) -> str | None:
    # Only replace absolute ids (task id, agent id, slot ids); labels stay.
    if value is None:
        return None
    text = value.replace(task_id, "<TASK>") if task_id else value
    text = _AGENT.sub("<AGENT>", text)
    match = _SLOT_ACTION.match(text)
    if match:
        return f"{match.group(1)}<N>{match.group(2) or ''}{match.group(3)}"
    match = _WAIVE_GATE.match(text)
    if match:
        return f"{match.group(1)}<ID>{match.group(2)}"
    text = re.sub(r"(item #)\d+", r"\1<ID>", text)
    if text.isdigit():
        return "<N>"
    return text


def _norm_json(value, task_id: str):
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if key in _ID_KEYS and isinstance(item, int):
                out[key] = "<ID>"
            else:
                out[key] = _norm_json(item, task_id)
        return out
    if isinstance(value, list):
        return [_norm_json(item, task_id) for item in value]
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        if value == NODE:
            return value
        return _norm_text(value, task_id)
    return value


def _norm_author(value, task_id: str):
    if value is None:
        return None
    return _norm_text(str(value), task_id)


def _audit_since(engine, marker: int, task_id: str = "") -> list[dict]:
    rows = engine.fetchall(
        "SELECT entity, entity_id, action, actor FROM audit_trail "
        "WHERE audit_id > %s ORDER BY audit_id",
        (marker,),
    )
    audits = []
    for row in rows:
        entity = str(row["entity"] or "")
        if entity == "task":
            entity_id = "<TASK>"
        elif entity == "decision":
            entity_id = "<DECISION>"
        elif entity == "pending_item":
            entity_id = "<PENDING>"
        else:
            entity_id = str(row["entity_id"] or "")
            if entity_id.startswith(PREFIX):
                entity_id = "<ID>"
        audits.append(
            {
                "entity": entity,
                "entity_id": entity_id,
                "action": _norm_text(str(row["action"] or ""), task_id),
                "actor": _norm_author(row["actor"], task_id),
            }
        )
    return audits


def _norm_ledger_ref(value) -> str:
    # Ledger slot_ref is the absolute slot id for Q/D and "<review_id>_<i>"
    # for F; normalise those ids so two tasks are comparable.
    text = str(value)
    if text.isdigit():
        return "<N>"
    return re.sub(r"^\d+_", "<RID>_", text)


def _snapshot(engine, task_id: str, marker: int) -> dict:
    task = engine.fetchone(
        "SELECT status, phase, updated_by FROM tasks WHERE task_id = %s",
        (task_id,),
    )
    notices = [
        {
            "notice_type": row["notice_type"],
            "recipient_role": row["recipient_role"],
            "is_pending": bool(row["is_pending"]),
            "body": _norm_json(json.loads(row["body"] or "{}"), task_id),
        }
        for row in engine.fetchall(
            "SELECT notice_type, recipient_role, is_pending, body FROM notices "
            "WHERE task_id = %s ORDER BY notice_id",
            (task_id,),
        )
    ]
    inbox = [
        {
            "message_type": row["message_type"],
            "status": row["status"],
            "recipient_role": row["recipient_role"],
            "sender": _norm_author(row["sender"], task_id),
            "body": _norm_json(json.loads(row["body"] or "{}"), task_id),
        }
        for row in engine.fetchall(
            "SELECT message_type, status, recipient_role, sender, body FROM inbox "
            "WHERE task_id = %s ORDER BY inbox_id",
            (task_id,),
        )
    ]
    qa = [
        {
            "question": row["question"],
            "answer": row["answer"],
            "status": row["status"],
            "filled_by": row["filled_by"],
        }
        for row in engine.fetchall(
            "SELECT question, answer, status, filled_by FROM qa "
            "WHERE task_id = %s ORDER BY qa_id",
            (task_id,),
        )
    ]
    decisions = [
        {
            "gate": _norm_text(row["gate"], task_id),
            "verdict": row["verdict"],
            "decided_by": row["decided_by"],
            "status": row["status"],
            "phase": row["phase"],
            "filled_by": row["filled_by"],
            "author": _norm_author(row["author"], task_id),
        }
        for row in engine.fetchall(
            "SELECT gate, verdict, decided_by, status, phase, filled_by, author "
            "FROM decisions WHERE task_id = %s ORDER BY decision_id",
            (task_id,),
        )
    ]
    reviews = [
        {
            "phase": row["phase"],
            "findings": _norm_json(json.loads(row["findings"] or "[]"), task_id),
        }
        for row in engine.fetchall(
            "SELECT phase, findings FROM reviews WHERE task_id = %s "
            "ORDER BY review_id",
            (task_id,),
        )
    ]
    ledger = [
        {
            "slot_type": row["slot_type"],
            "slot_ref": _norm_ledger_ref(row["slot_ref"]),
            "summary": row["summary"],
            "resolution": row["resolution"],
            "resolved_by": row["resolved_by"],
            "evidence": row["evidence"],
            "confidence": row["confidence"],
            "status": row["status"],
            "author": _norm_author(row["author"], task_id),
            "filled_by": row["filled_by"],
        }
        for row in engine.fetchall(
            "SELECT slot_type, slot_ref, summary, resolution, resolved_by, evidence, "
            "confidence, status, author, filled_by FROM slot_resolutions "
            "WHERE task_id = %s ORDER BY resolution_id",
            (task_id,),
        )
    ]
    claims = [
        {"status": row["status"]}
        for row in engine.fetchall(
            "SELECT status FROM claims WHERE task_id = %s ORDER BY claim_id",
            (task_id,),
        )
    ]
    return {
        "task": dict(task) if task is not None else None,
        "audit": _audit_since(engine, marker, task_id),
        "notices": notices,
        "inbox": inbox,
        "qa": qa,
        "decisions": decisions,
        "reviews": reviews,
        "ledger": ledger,
        "claims": claims,
    }


def _worker(engine, task_id: str, pid: int) -> str:
    return declare_role(
        engine,
        "worker",
        pid=pid,
        harness="codex",
        task_id=task_id,
        node_id=NODE,
        project_id=PROJECT,
    )["agent_id"]


# ---------------------------------------------------------------------------
# slots:submit — Qn, Dn, Fn
# ---------------------------------------------------------------------------


@requires_db
def test_parity_slots_submit_qn(env):
    port, eng = env["port"], env["engine"]
    caller = human_caller(node_id=NODE)
    a = _new_task(eng, "par-qn-a")
    b = _new_task(eng, "par-qn-b")
    try:
        qa_a = ask_qa(
            eng, a, "parity colour?", agent_id=_worker(eng, a, 993101),
            slot_ref="1", human_trigger="human-only-info",
        )
        qa_b = ask_qa(
            eng, b, "parity colour?", agent_id=_worker(eng, b, 993102),
            slot_ref="1", human_trigger="human-only-info",
        )
        qa_id_a, qa_id_b = int(qa_a["qa_id"]), int(qa_b["qa_id"])

        marker_a = _marker(eng)
        body = _ok(post(port, f"{BASE}/tasks/{a}/slots:submit", {"answers": [{
            "slot_type": "Q", "slot_id": qa_id_a, "slot_ref": "Q1",
            "value": "Blue",
            "base_updated_at": _base(eng, "qa", "qa_id", qa_id_a),
        }]}))
        snap_a = _snapshot(eng, a, marker_a)

        marker_b = _marker(eng)
        res_b = bv.submit_slots(eng, caller, bv.SlotSubmitInput(
            task_id=b,
            answers=[bv.SlotAnswerInput(
                slot_type="Q", slot_id=qa_id_b, slot_ref="Q1", value="Blue",
                base_updated_at=_base(eng, "qa", "qa_id", qa_id_b),
            )],
        ))
        snap_b = _snapshot(eng, b, marker_b)

        assert snap_a == snap_b
        assert snap_a["task"]["status"] == "IN_PROGRESS"
        assert [row["answer"] for row in snap_a["qa"]] == ["Blue"]
        assert snap_a["qa"][0]["status"] == "ANSWERED"
        assert snap_a["qa"][0]["filled_by"] == "human"
        assert any(
            row["message_type"] == "qa_answer" and row["status"] == "RELEASED"
            for row in snap_a["inbox"]
        )
        assert len(snap_a["ledger"]) == 1
        assert snap_a["ledger"][0]["filled_by"] == "human"
        actions = [row["action"] for row in snap_a["audit"]]
        assert "slots:submit" in actions
        assert any(action.startswith("slot:Q") for action in actions)
        assert body["task_status"] == res_b.task_status
        assert [item["value"] for item in body["applied"]] == [
            item["value"] for item in res_b.applied
        ]
        assert [item["slot_ref"] for item in body["applied"]] == [
            item["slot_ref"] for item in res_b.applied
        ]
    finally:
        _drop_task(eng, a)
        _drop_task(eng, b)


@requires_db
def test_parity_slots_submit_dn(env):
    port, eng = env["port"], env["engine"]
    caller = human_caller(node_id=NODE)
    a = _new_task(eng, "par-dn-a")
    b = _new_task(eng, "par-dn-b")
    try:
        dec_a = int(
            fill_decision(eng, a, "plan-approval", "REJECT", release=False)[
                "decision_id"
            ]
        )
        dec_b = int(
            fill_decision(eng, b, "plan-approval", "REJECT", release=False)[
                "decision_id"
            ]
        )

        marker_a = _marker(eng)
        body = _ok(post(port, f"{BASE}/tasks/{a}/slots:submit", {"answers": [{
            "slot_type": "D", "slot_id": dec_a, "slot_ref": "D1",
            "value": "APPROVE",
            "base_updated_at": _base(eng, "decisions", "decision_id", dec_a),
        }]}))
        snap_a = _snapshot(eng, a, marker_a)

        marker_b = _marker(eng)
        res_b = bv.submit_slots(eng, caller, bv.SlotSubmitInput(
            task_id=b,
            answers=[bv.SlotAnswerInput(
                slot_type="D", slot_id=dec_b, slot_ref="D1", value="APPROVE",
                base_updated_at=_base(eng, "decisions", "decision_id", dec_b),
            )],
        ))
        snap_b = _snapshot(eng, b, marker_b)

        assert snap_a == snap_b
        statuses = [row["status"] for row in snap_a["decisions"]]
        assert statuses == ["HELD", "RELEASED"]
        assert snap_a["decisions"][1]["verdict"] == "APPROVE"
        assert snap_a["decisions"][1]["decided_by"] == "human"
        assert snap_a["decisions"][1]["filled_by"] == "human"
        assert any(
            row["message_type"] == "gate_decision" and row["status"] == "RELEASED"
            for row in snap_a["inbox"]
        )
        assert len(snap_a["ledger"]) == 1
        assert snap_a["ledger"][0]["slot_type"] == "D"
        assert body["applied"][0]["value"] == "APPROVE"
        assert body["task_status"] == res_b.task_status
    finally:
        _drop_task(eng, a)
        _drop_task(eng, b)


@requires_db
def test_parity_slots_submit_fn_fix_and_defer(env):
    port, eng = env["port"], env["engine"]
    caller = human_caller(node_id=NODE)
    a = _new_task(eng, "par-fn-a", phase="code-review")
    b = _new_task(eng, "par-fn-b", phase="code-review")
    findings = [
        {"finding": "F1", "severity": "minor", "verdict": None},
        {"finding": "F2", "severity": "minor", "verdict": None},
    ]
    try:
        rev_a = int(eng.fetchone(
            "INSERT INTO reviews (task_id, phase, findings, created_at) "
            "VALUES (%s, 'code-review', %s, %s) RETURNING review_id",
            (a, json.dumps(findings), now_epoch()),
        )["review_id"])
        rev_b = int(eng.fetchone(
            "INSERT INTO reviews (task_id, phase, findings, created_at) "
            "VALUES (%s, 'code-review', %s, %s) RETURNING review_id",
            (b, json.dumps(findings), now_epoch()),
        )["review_id"])

        marker_a = _marker(eng)
        _ok(post(port, f"{BASE}/tasks/{a}/slots:submit", {"answers": [{
            "slot_type": "F", "slot_id": rev_a, "review_id": rev_a,
            "finding_index": 0, "finding_ref": "F1", "value": "FIX",
            "base_updated_at": _base(eng, "reviews", "review_id", rev_a),
        }]}))
        defer_body = _ok(post(port, f"{BASE}/tasks/{a}/slots:submit", {"answers": [{
            "slot_type": "F", "slot_id": rev_a, "review_id": rev_a,
            "finding_index": 1, "finding_ref": "F2", "value": "DEFER",
            "base_updated_at": _base(eng, "reviews", "review_id", rev_a),
        }]}))
        snap_a = _snapshot(eng, a, marker_a)

        marker_b = _marker(eng)
        bv.submit_slots(eng, caller, bv.SlotSubmitInput(
            task_id=b,
            answers=[bv.SlotAnswerInput(
                slot_type="F", slot_id=rev_b, review_id=rev_b,
                finding_index=0, finding_ref="F1", value="FIX",
                base_updated_at=_base(eng, "reviews", "review_id", rev_b),
            )],
        ))
        bv.submit_slots(eng, caller, bv.SlotSubmitInput(
            task_id=b,
            answers=[bv.SlotAnswerInput(
                slot_type="F", slot_id=rev_b, review_id=rev_b,
                finding_index=1, finding_ref="F2", value="DEFER",
                base_updated_at=_base(eng, "reviews", "review_id", rev_b),
            )],
        ))
        snap_b = _snapshot(eng, b, marker_b)

        assert snap_a == snap_b
        verdicts = [
            finding.get("verdict")
            for review in snap_a["reviews"]
            for finding in review["findings"]
        ]
        assert verdicts == ["FIX", "DEFER"]
        waived = [
            row for row in snap_a["decisions"] if row["gate"].startswith("waive:")
        ]
        assert len(waived) == 1
        assert waived[0]["verdict"] == "WAIVE"
        assert waived[0]["status"] == "RELEASED"
        assert defer_body["applied"][0]["value"] == "DEFER"
    finally:
        _drop_task(eng, a)
        _drop_task(eng, b)


# ---------------------------------------------------------------------------
# gates
# ---------------------------------------------------------------------------


@requires_db
def test_parity_gate_fill_release(env):
    port, eng = env["port"], env["engine"]
    caller = human_caller(node_id=NODE)
    a = _new_task(eng, "par-gate-a")
    b = _new_task(eng, "par-gate-b")
    try:
        marker_a = _marker(eng)
        body = _ok(post(port, f"{BASE}/gates:fill-release", {
            "task_id": a, "gate": "plan-approval", "verdict": "APPROVE",
            "decided_by": "human",
        }))
        snap_a = _snapshot(eng, a, marker_a)

        marker_b = _marker(eng)
        res_b = bv.fill_gate(eng, caller, bv.GateFillInput(
            task_id=b, gate="plan-approval", verdict="APPROVE",
            decided_by="human",
        ))
        snap_b = _snapshot(eng, b, marker_b)

        assert snap_a == snap_b
        assert snap_a["decisions"][0]["status"] == "RELEASED"
        assert snap_a["decisions"][0]["verdict"] == "APPROVE"
        assert snap_a["decisions"][0]["decided_by"] == "human"
        assert snap_a["decisions"][0]["filled_by"] == "human"
        assert body["status"] == "RELEASED" == res_b.status
        assert body["verdict"] == "APPROVE" == res_b.verdict
        assert body["gate"] == "plan-approval" == res_b.gate
        assert any(
            row["message_type"] == "gate_decision" and row["status"] == "RELEASED"
            for row in snap_a["inbox"]
        )
        actions = [row["action"] for row in snap_a["audit"]]
        assert "decision:fill" in actions and "decision:release" in actions
    finally:
        _drop_task(eng, a)
        _drop_task(eng, b)


@requires_db
def test_parity_release_gate_decision(env):
    port, eng = env["port"], env["engine"]
    caller = human_caller(node_id=NODE)
    a = _new_task(eng, "par-rel-a")
    b = _new_task(eng, "par-rel-b")
    try:
        dec_a = int(
            fill_decision(eng, a, "plan-approval", "APPROVE", release=False)[
                "decision_id"
            ]
        )
        dec_b = int(
            fill_decision(eng, b, "plan-approval", "APPROVE", release=False)[
                "decision_id"
            ]
        )

        marker_a = _marker(eng)
        body = _ok(post(port, f"{BASE}/gates/{dec_a}/release", {}))
        snap_a = _snapshot(eng, a, marker_a)

        marker_b = _marker(eng)
        res_b = bv.release_gate(
            eng, caller, bv.GateReleaseInput(decision_id=dec_b)
        )
        snap_b = _snapshot(eng, b, marker_b)

        assert snap_a == snap_b
        assert snap_a["decisions"][0]["status"] == "RELEASED"
        assert any(
            row["message_type"] == "gate_decision" and row["status"] == "RELEASED"
            for row in snap_a["inbox"]
        )
        assert body["status"] == "RELEASED" == res_b.status
        actions = [row["action"] for row in snap_a["audit"]]
        assert "decision:release" in actions
    finally:
        _drop_task(eng, a)
        _drop_task(eng, b)


# ---------------------------------------------------------------------------
# park / resume / cancel / spawn
# ---------------------------------------------------------------------------


@requires_db
def test_parity_park_and_resume(env):
    port, eng = env["port"], env["engine"]
    caller = human_caller(node_id=NODE)
    a = _new_task(eng, "par-park-a")
    b = _new_task(eng, "par-park-b")
    try:
        marker_a = _marker(eng)
        parked = _ok(post(port, f"{BASE}/tasks/{a}/park", {}))
        resumed = _ok(post(port, f"{BASE}/tasks/{a}/resume", {}))
        snap_a = _snapshot(eng, a, marker_a)

        marker_b = _marker(eng)
        rb_park = bv.park_task(eng, caller, bv.TaskIdInput(task_id=b))
        rb_resume = bv.resume_task(eng, caller, bv.TaskIdInput(task_id=b))
        snap_b = _snapshot(eng, b, marker_b)

        assert snap_a == snap_b
        assert parked["status"] == "ON_STALE" == rb_park.status
        assert parked["previous_status"] == "IN_PROGRESS"
        assert resumed["status"] == "IN_PROGRESS" == rb_resume.status
        assert snap_a["task"]["status"] == "IN_PROGRESS"
        actions = [row["action"] for row in snap_a["audit"]]
        assert "park:on_stale:manual" in actions
        assert "resume:IN_PROGRESS" in actions
    finally:
        _drop_task(eng, a)
        _drop_task(eng, b)


@requires_db
def test_parity_cancel_task(env):
    port, eng = env["port"], env["engine"]
    caller = human_caller(node_id=NODE)
    a = _new_task(eng, "par-cancel-a")
    b = _new_task(eng, "par-cancel-b")
    try:
        marker_a = _marker(eng)
        body = _ok(post(port, f"{BASE}/tasks/{a}/cancel", {
            "evidence": "parity cancel order",
        }))
        snap_a = _snapshot(eng, a, marker_a)

        marker_b = _marker(eng)
        res_b = bv.cancel_task(eng, caller, bv.CancelTaskInput(
            task_id=b, evidence="parity cancel order",
        ))
        snap_b = _snapshot(eng, b, marker_b)

        assert snap_a == snap_b
        assert body["status"] == "CANCEL" == res_b.status
        assert snap_a["task"]["status"] == "CANCEL"
        kinds = sorted(row["notice_type"] for row in snap_a["notices"])
        assert kinds == ["claim_change", "task_cancelled"]
        assert all(row["is_pending"] is True for row in snap_a["notices"])
        assert any(
            "transition:cancel:human-order:parity cancel order" in row["action"]
            for row in snap_a["audit"]
        )
        assert any(row["actor"] == "human" for row in snap_a["audit"])
    finally:
        _drop_task(eng, a)
        _drop_task(eng, b)


@requires_db
def test_parity_spawn_worker(env):
    port, eng = env["port"], env["engine"]
    caller = human_caller(node_id=NODE)
    a = _new_task(eng, "par-spawn-a")
    b = _new_task(eng, "par-spawn-b")
    set_node_paused(eng, NODE, False, "human")
    try:
        marker_a = _marker(eng)
        body = _ok(post(port, f"{BASE}/tasks/{a}/spawn", {"phase": "plan"}))
        snap_a = _snapshot(eng, a, marker_a)

        marker_b = _marker(eng)
        res_b = bv.spawn_worker(eng, caller, bv.SpawnWorkerInput(
            task_id=b, phase="plan", role="worker",
        ))
        snap_b = _snapshot(eng, b, marker_b)

        assert snap_a == snap_b
        assert body["phase"] == "plan" == res_b.phase
        assert body["role"] == "worker" == res_b.role
        assert body["spawned"] is True and res_b.spawned is True
        assert body["area_id"] == res_b.area_id
        assert body["form_id"] == res_b.form_id == "feature"
        assert body["form_version"] == res_b.form_version
        assert len(snap_a["notices"]) == 1
        notice = snap_a["notices"][0]
        assert notice["notice_type"] == "spawn"
        assert notice["recipient_role"] == "worker"
        assert notice["is_pending"] is True
        assert notice["body"]["target_node_id"] == NODE
        actions = [row["action"] for row in snap_a["audit"]]
        assert "spawn:worker:plan" in actions
    finally:
        _drop_task(eng, a)
        _drop_task(eng, b)


# ---------------------------------------------------------------------------
# pending area
# ---------------------------------------------------------------------------


@requires_db
def test_parity_pending_promote_and_dismiss(env):
    port, eng = env["port"], env["engine"]
    caller = human_caller(node_id=NODE)
    promoted: list[str] = []
    items: list[int] = []
    try:
        item_a = int(add_pending(
            eng, PREFIX + "par-promote-idea", source="plane", author="plane",
            project_id=PROJECT,
        )["pending_id"])
        item_b = int(add_pending(
            eng, PREFIX + "par-promote-idea", source="plane", author="plane",
            project_id=PROJECT,
        )["pending_id"])
        items += [item_a, item_b]

        marker_a = _marker(eng)
        body = _ok(post(port, f"{BASE}/pending-area/{item_a}/promote", {
            "project_id": PROJECT,
        }))
        task_a = str(body["task_id"])
        promoted.append(task_a)
        snap_a = _snapshot(eng, task_a, marker_a)
        row_a = eng.fetchone(
            "SELECT state, project_id, updated_by FROM pending_items "
            "WHERE pending_id = %s",
            (item_a,),
        )
        goal_a = eng.fetchone(
            "SELECT goal FROM tasks WHERE task_id = %s", (task_a,)
        )["goal"]

        marker_b = _marker(eng)
        res_b = bv.decide_pending(eng, caller, bv.PendingDecideInput(
            pending_id=item_b, decision="promote", project_id=PROJECT,
        ))
        task_b = str(res_b.task_id)
        promoted.append(task_b)
        snap_b = _snapshot(eng, task_b, marker_b)
        row_b = eng.fetchone(
            "SELECT state, project_id, updated_by FROM pending_items "
            "WHERE pending_id = %s",
            (item_b,),
        )
        goal_b = eng.fetchone(
            "SELECT goal FROM tasks WHERE task_id = %s", (task_b,)
        )["goal"]

        assert snap_a == snap_b
        assert dict(row_a) == dict(row_b)
        assert row_a["state"] == "PROMOTED" == body["state"] == res_b.state
        assert body["status"] == "PROMOTED"
        assert row_a["project_id"] == PROJECT
        assert snap_a["task"]["phase"] == "intake"
        assert snap_a["task"]["status"] == "PLANNED"
        assert _norm_text(goal_a, task_a) == _norm_text(goal_b, task_b)
        actions = [row["action"] for row in snap_a["audit"]]
        assert "decide:promote" in actions
        assert any(row["entity"] == "task" for row in snap_a["audit"])

        # dismiss — item terminal state + audit equal on both paths
        dis_a = int(add_pending(
            eng, PREFIX + "par-dismiss-idea", source="plane", author="plane",
            project_id=PROJECT,
        )["pending_id"])
        dis_b = int(add_pending(
            eng, PREFIX + "par-dismiss-idea", source="plane", author="plane",
            project_id=PROJECT,
        )["pending_id"])
        items += [dis_a, dis_b]

        marker_da = _marker(eng)
        dbody = _ok(post(port, f"{BASE}/pending-area/{dis_a}/dismiss", {}))
        da_state = eng.fetchone(
            "SELECT state, project_id, updated_by FROM pending_items "
            "WHERE pending_id = %s",
            (dis_a,),
        )
        da_audit = _audit_since(eng, marker_da)

        marker_db = _marker(eng)
        dres_b = bv.decide_pending(eng, caller, bv.PendingDecideInput(
            pending_id=dis_b, decision="dismiss",
        ))
        db_state = eng.fetchone(
            "SELECT state, project_id, updated_by FROM pending_items "
            "WHERE pending_id = %s",
            (dis_b,),
        )
        db_audit = _audit_since(eng, marker_db)

        assert dict(da_state) == dict(db_state)
        assert da_audit == db_audit
        assert da_state["state"] == "DISMISSED"
        assert dbody["state"] == dres_b.state == "DISMISSED"
        assert dbody["status"] == "DISMISSED"
        assert normalise_actions(da_audit) == ["decide:dismiss"]
    finally:
        for pending_id in items:
            eng.execute(
                "DELETE FROM pending_items WHERE pending_id = %s", (pending_id,)
            )
        for task_id in promoted:
            _drop_task(eng, task_id)


def normalise_actions(audit: list[dict]) -> list[str]:
    return [row["action"] for row in audit]


# ---------------------------------------------------------------------------
# node pause / resume
# ---------------------------------------------------------------------------


@requires_db
def test_parity_node_pause_and_resume(env):
    port, eng = env["port"], env["engine"]
    caller = human_caller(node_id=NODE)
    set_node_paused(eng, NODE, False, "human")
    try:
        def state() -> dict:
            return dict(eng.fetchone(
                "SELECT paused, paused_by FROM nodes WHERE node_id = %s", (NODE,)
            ))

        marker_a = _marker(eng)
        paused_body = _ok(post(port, f"{BASE}/node/pause", {}))
        state_a, audit_a = state(), _audit_since(eng, marker_a)

        marker_ar = _marker(eng)
        resumed_body = _ok(post(port, f"{BASE}/node/resume", {}))
        state_ar, audit_ar = state(), _audit_since(eng, marker_ar)

        marker_b = _marker(eng)
        bv.pause_node(eng, caller)
        state_b, audit_b = state(), _audit_since(eng, marker_b)

        marker_br = _marker(eng)
        bv.resume_node(eng, caller)
        state_br, audit_br = state(), _audit_since(eng, marker_br)

        assert state_a == state_b
        assert audit_a == audit_b
        assert state_ar == state_br
        assert audit_ar == audit_br
        assert paused_body["paused"] is True and state_a["paused"] is True
        assert state_a["paused_by"] == "human"
        assert resumed_body["paused"] is False and state_ar["paused"] is False
        assert [row["action"] for row in audit_a] == ["pause:set"]
        assert [row["action"] for row in audit_ar] == ["pause:resume"]
        assert audit_a[0]["actor"] == "human"
    finally:
        set_node_paused(eng, NODE, False, "human")
