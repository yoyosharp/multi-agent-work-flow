"""Contract tests cho các lệnh ghi (Phase 4): POST dưới /api/board/v1.

Mỗi nhóm endpoint: thành công, từ chối nguyên văn, stale rollback cả batch,
replay idempotent, CSRF thất bại, DB-down, 404/422, actor không lấy từ thân
yêu cầu. Chạy trên socket thật (uvicorn) + DB scratch.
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
    error_payload,
    http_request,
    make_config,
    requires_db,
    seed_fixture,
    start_server,
)
from workflow_app.board_views.dto import implicit_area  # noqa: E402
from workflow_app.bff import create_app  # noqa: E402
from workflow_app.config import load_config  # noqa: E402
from workflow_app.db import connect, now_epoch  # noqa: E402
from workflow_app.pause import set_node_paused  # noqa: E402
from workflow_app.pending import add_pending  # noqa: E402
from workflow_app.plane import create_task  # noqa: E402

BASE = "/api/board/v1"
REQUEST_ID_RE = re.compile(r"^bff-[0-9a-f]{16}$")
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


def _csrf(port: int) -> tuple[str, str]:
    """Lấy token CSRF + cookie từ bootstrap (đúng luồng FE)."""
    boot = http_request(port, f"{BASE}/bootstrap")
    assert boot.status == 200, boot.text[:300]
    body = boot.json()
    token = body["csrf_token"]
    return token, f"board_csrf={token}"


def post(
    port: int,
    path: str,
    body: dict | None = None,
    *,
    csrf: tuple[str, str] | None = None,
    idempotency_key: str | None = None,
    headers: dict[str, str] | None = None,
):
    token, cookie = csrf if csrf is not None else _csrf(port)
    hdrs = {
        "Cookie": cookie,
        "X-Board-CSRF": token,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if idempotency_key:
        hdrs["Idempotency-Key"] = idempotency_key
    if headers:
        hdrs.update(headers)
    payload = json.dumps(body if body is not None else {}).encode("utf-8")
    return http_request(port, path, method="POST", headers=hdrs, body=payload)


def _assert_error(result, status: int, code: str) -> dict:
    assert result.status == status, (result.status, result.text[:400])
    body = error_payload(result)
    assert body["code"] == code, body
    assert body["message"]
    assert REQUEST_ID_RE.match(body["request_id"])
    return body


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    eng = connect(load_config().db_dsn)
    tmp = tmp_path_factory.mktemp("bff-commands")
    try:
        data = seed_fixture(eng, tmp)
        srv = build_server(tmp)
        try:
            yield {"engine": eng, "data": data, "port": srv.port, "tmp": tmp}
        finally:
            srv.close()
    finally:
        cleanup_test_data(eng)
        eng.close()


def _new_task(
    engine,
    suffix: str,
    *,
    phase: str = "plan",
    status: str = "IN_PROGRESS",
) -> str:
    """Task mới tinh (form feature v5) cho một test, dọn ở cuối test."""
    task_id = PREFIX + suffix
    create_task(
        engine, "feature", f"bff command test {suffix}", PROJECT, task_id=task_id
    )
    engine.execute(
        "UPDATE tasks SET phase = %s, status = %s WHERE task_id = %s",
        (phase, status, task_id),
    )
    return task_id


def _drop_task(engine, task_id: str) -> None:
    for table in TASK_TABLES:
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


def _slot_base(engine, table: str, id_col: str, id_value: int) -> int:
    row = engine.fetchone(
        f"SELECT updated_at FROM {table} WHERE {id_col} = %s", (id_value,)
    )
    return int(row["updated_at"] or 0)


# ---------------------------------------------------------------------------
# slots:submit — Qn / Dn / Fn, stale rollback, base bắt buộc
# ---------------------------------------------------------------------------


@requires_db
def test_slots_submit_qn_success_and_notice(env):
    """Qn: một transaction, trả applied + task_status, notice RELEASED, ledger."""
    port = env["port"]
    eng = env["engine"]
    data = env["data"]
    task_id = data["task_id"]
    qa_id = data["qa_id"]
    base = _slot_base(eng, "qa", "qa_id", qa_id)
    result = post(
        port,
        f"{BASE}/tasks/{task_id}/slots:submit",
        {"answers": [{
            "slot_type": "Q",
            "slot_id": qa_id,
            "slot_ref": "Q1",
            "value": "Xanh dương",
            "base_updated_at": base,
        }]},
    )
    assert result.status == 200, result.text[:400]
    body = result.json()
    assert body["task_status"], body
    assert len(body["applied"]) == 1
    assert body["applied"][0]["slot_type"] == "Q"
    assert body["applied"][0]["slot_id"] == qa_id
    assert body["applied"][0]["value"] == "Xanh dương"
    assert body["skipped"] == []
    row = eng.fetchone(
        "SELECT answer, status, filled_by FROM qa WHERE qa_id = %s", (qa_id,)
    )
    assert row["answer"] == "Xanh dương"
    assert row["status"] == "ANSWERED"
    assert row["filled_by"] == "human"
    inbox = eng.fetchall(
        "SELECT message_type, status, body FROM inbox WHERE task_id = %s "
        "AND message_type = 'qa_answer' ORDER BY inbox_id DESC LIMIT 1",
        (task_id,),
    )
    assert inbox and inbox[0]["status"] == "RELEASED"
    assert json.loads(inbox[0]["body"])["answer"] == "Xanh dương"
    ledger = eng.fetchall(
        "SELECT slot_type, slot_ref, resolution, resolved_by, filled_by "
        "FROM slot_resolutions WHERE task_id = %s ORDER BY resolution_id DESC "
        "LIMIT 1",
        (task_id,),
    )
    assert ledger and ledger[0]["slot_type"] == "Q"
    assert ledger[0]["resolution"] == "Xanh dương"
    assert ledger[0]["resolved_by"] == "human"
    assert ledger[0]["filled_by"] == "human"
    audit = eng.fetchall(
        "SELECT action FROM audit_trail WHERE entity = 'task' AND entity_id = %s "
        "ORDER BY audit_id DESC LIMIT 5",
        (task_id,),
    )
    assert any(row["action"] == "slots:submit" for row in audit)


@requires_db
def test_slots_submit_dn_fill_release_resumes_parked_task(env):
    """Dn: fill + release một bước; task ON_STALE được touch → resume."""
    port = env["port"]
    eng = env["engine"]
    task_id = _new_task(eng, "dn-submit", phase="plan", status="IN_PROGRESS")
    try:
        from workflow_app.human import fill_decision
        from workflow_app.stale import park_task as stale_park

        seed_dec = fill_decision(
            eng, task_id, "plan-approval", "REJECT", release=False
        )
        decision_id = int(seed_dec["decision_id"])
        stale_park(eng, task_id, actor="human")
        assert eng.fetchone(
            "SELECT status FROM tasks WHERE task_id = %s", (task_id,)
        )["status"] == "ON_STALE"
        base = _slot_base(eng, "decisions", "decision_id", decision_id)
        result = post(
            port,
            f"{BASE}/tasks/{task_id}/slots:submit",
            {"answers": [{
                "slot_type": "D",
                "slot_id": decision_id,
                "slot_ref": "D1",
                "value": "APPROVE",
                "base_updated_at": base,
            }]},
        )
        assert result.status == 200, result.text[:400]
        body = result.json()
        assert body["applied"] and body["applied"][0]["slot_type"] == "D"
        assert body["applied"][0]["value"] == "APPROVE"
        # Task được touch (human action) → rời ON_STALE về trạng thái theo phase
        assert body["task_status"] == "IN_PROGRESS"
        task_row = eng.fetchone(
            "SELECT status FROM tasks WHERE task_id = %s", (task_id,)
        )
        assert task_row["status"] == "IN_PROGRESS"
        released = eng.fetchall(
            "SELECT decision_id, gate, verdict, status FROM decisions "
            "WHERE task_id = %s AND gate = 'plan-approval' "
            "ORDER BY decision_id DESC LIMIT 2",
            (task_id,),
        )
        assert released[0]["verdict"] == "APPROVE"
        assert released[0]["status"] == "RELEASED"
    finally:
        _drop_task(eng, task_id)


@requires_db
def test_slots_submit_fn_fix_then_defer_waiver(env):
    """Fn: FIX ghi verdict vào findings; DEFER sinh quyết định waiver RELEASED."""
    port = env["port"]
    eng = env["engine"]
    task_id = _new_task(eng, "fn-submit", phase="code-review")
    try:
        findings = [
            {"finding": "F1", "severity": "minor", "verdict": None},
            {"finding": "F2", "severity": "minor", "verdict": None},
        ]
        row = eng.fetchone(
            "INSERT INTO reviews (task_id, phase, findings, created_at) "
            "VALUES (%s, 'code-review', %s, %s) RETURNING review_id",
            (task_id, json.dumps(findings), now_epoch()),
        )
        review_id = int(row["review_id"])
        base = _slot_base(eng, "reviews", "review_id", review_id)
        fix = post(
            port,
            f"{BASE}/tasks/{task_id}/slots:submit",
            {"answers": [{
                "slot_type": "F",
                "slot_id": review_id,
                "review_id": review_id,
                "finding_index": 0,
                "finding_ref": "F1",
                "value": "FIX",
                "base_updated_at": base,
            }]},
        )
        assert fix.status == 200, fix.text[:400]
        assert fix.json()["applied"][0]["slot_type"] == "F"
        stored = eng.fetchone(
            "SELECT findings, updated_at FROM reviews WHERE review_id = %s",
            (review_id,),
        )
        assert json.loads(stored["findings"])[0]["verdict"] == "FIX"
        # Lần Submit thứ hai (base tươi) — DEFER → waiver decision
        defer = post(
            port,
            f"{BASE}/tasks/{task_id}/slots:submit",
            {"answers": [{
                "slot_type": "F",
                "slot_id": review_id,
                "review_id": review_id,
                "finding_index": 1,
                "finding_ref": "F2",
                "value": "DEFER",
                "base_updated_at": int(stored["updated_at"]),
            }]},
        )
        assert defer.status == 200, defer.text[:400]
        decisions = eng.fetchall(
            "SELECT gate, verdict, status FROM decisions WHERE task_id = %s "
            "AND gate LIKE 'waive:%%'",
            (task_id,),
        )
        assert decisions, "DEFER phải sinh quyết định waiver"
        assert decisions[0]["gate"] == f"waive:{review_id}:F2"
        assert decisions[0]["verdict"] == "WAIVE"
        assert decisions[0]["status"] == "RELEASED"
    finally:
        _drop_task(eng, task_id)


@requires_db
def test_slots_submit_fn_batch_fix_and_defer_both_persist(env):
    """Fn-5 (Phase 5): 2 câu Fn trong CÙNG một batch qua HTTP — FIX + DEFER
    đều được ghi (áp dụng tuần tự trên findings đang tiến hoá) và chỉ DEFER
    sinh waiver."""
    port = env["port"]
    eng = env["engine"]
    task_id = _new_task(eng, "fn-batch", phase="code-review")
    try:
        findings = [
            {"finding": "F1", "severity": "minor", "verdict": None},
            {"finding": "F2", "severity": "minor", "verdict": None},
        ]
        row = eng.fetchone(
            "INSERT INTO reviews (task_id, phase, findings, created_at) "
            "VALUES (%s, 'code-review', %s, %s) RETURNING review_id",
            (task_id, json.dumps(findings), now_epoch()),
        )
        review_id = int(row["review_id"])
        base = _slot_base(eng, "reviews", "review_id", review_id)
        r = post(
            port,
            f"{BASE}/tasks/{task_id}/slots:submit",
            {"answers": [
                {
                    "slot_type": "F",
                    "slot_id": review_id,
                    "review_id": review_id,
                    "finding_index": 0,
                    "finding_ref": "F1",
                    "value": "FIX",
                    "base_updated_at": base,
                },
                {
                    "slot_type": "F",
                    "slot_id": review_id,
                    "review_id": review_id,
                    "finding_index": 1,
                    "finding_ref": "F2",
                    "value": "DEFER",
                    "base_updated_at": base,
                },
            ]},
        )
        assert r.status == 200, r.text[:400]
        applied = r.json()["applied"]
        assert [(a["slot_type"], a["slot_ref"], a["value"]) for a in applied] == [
            ("F", "F1", "FIX"),
            ("F", "F2", "DEFER"),
        ]
        stored = json.loads(
            eng.fetchone(
                "SELECT findings FROM reviews WHERE review_id = %s",
                (review_id,),
            )["findings"]
        )
        assert [finding["verdict"] for finding in stored] == ["FIX", "DEFER"]
        decisions = eng.fetchall(
            "SELECT gate, verdict, status FROM decisions WHERE task_id = %s "
            "AND gate LIKE 'waive:%%'",
            (task_id,),
        )
        assert len(decisions) == 1
        assert decisions[0]["gate"] == f"waive:{review_id}:F2"
        assert decisions[0]["verdict"] == "WAIVE"
        assert decisions[0]["status"] == "RELEASED"
    finally:
        _drop_task(eng, task_id)


@requires_db
def test_slots_submit_stale_rolls_back_whole_batch(env):
    """base_updated_at lệch -> 409 stale_slot, KHÔNG ghi một phần."""
    port = env["port"]
    eng = env["engine"]
    data = env["data"]
    task_id = data["task_id"]
    qa_id = data["qa_id"]
    before = eng.fetchone("SELECT answer FROM qa WHERE qa_id = %s", (qa_id,))
    before_decisions = eng.fetchone(
        "SELECT count(*) AS n FROM decisions WHERE task_id = %s", (task_id,)
    )["n"]
    before_ledger = eng.fetchone(
        "SELECT count(*) AS n FROM slot_resolutions WHERE task_id = %s",
        (task_id,),
    )["n"]
    result = post(
        port,
        f"{BASE}/tasks/{task_id}/slots:submit",
        {"answers": [
            {
                "slot_type": "Q",
                "slot_id": qa_id,
                "slot_ref": "Q1",
                "value": "Giá trị mới",
                "base_updated_at": _slot_base(eng, "qa", "qa_id", qa_id),
            },
            {
                "slot_type": "D",
                "slot_id": data["decision_id"],
                "slot_ref": "D1",
                "value": "REJECT",
                "base_updated_at": 1,
            },
        ]},
    )
    body = _assert_error(result, 409, "stale_slot")
    assert body["details"]["slot_ref"] == "D1"
    assert body["details"]["current_value"] == "proceed"
    assert isinstance(body["details"]["updated_at"], int)
    after = eng.fetchone("SELECT answer FROM qa WHERE qa_id = %s", (qa_id,))
    assert after["answer"] == before["answer"], "không được ghi một phần"
    after_decisions = eng.fetchone(
        "SELECT count(*) AS n FROM decisions WHERE task_id = %s", (task_id,)
    )["n"]
    after_ledger = eng.fetchone(
        "SELECT count(*) AS n FROM slot_resolutions WHERE task_id = %s",
        (task_id,),
    )["n"]
    assert after_decisions == before_decisions
    assert after_ledger == before_ledger


@requires_db
def test_slots_submit_requires_base_updated_at(env):
    """Thiếu base_updated_at -> 422 validation_error (không lọt chốt stale)."""
    port = env["port"]
    data = env["data"]
    result = post(
        port,
        f"{BASE}/tasks/{data['task_id']}/slots:submit",
        {"answers": [{
            "slot_type": "Q",
            "slot_id": data["qa_id"],
            "value": "x",
        }]},
    )
    body = _assert_error(result, 422, "validation_error")
    locs = [f["loc"] for f in body["details"]["fields"]]
    assert any("base_updated_at" in loc for loc in locs), locs


# ---------------------------------------------------------------------------
# CSRF + Idempotency-Key
# ---------------------------------------------------------------------------


@requires_db
def test_csrf_failures_on_every_command(env):
    """Thiếu header / sai token / thiếu cookie -> 403 csrf_failed trên mọi POST."""
    port = env["port"]
    data = env["data"]
    paths_and_bodies = [
        (f"{BASE}/tasks/{data['task_id']}/slots:submit",
         {"answers": [{"slot_type": "Q", "slot_id": 1, "value": "x"}]}),
        (f"{BASE}/gates:fill-release",
         {"task_id": data["task_id"], "gate": "plan-approval", "verdict": "APPROVE"}),
        (f"{BASE}/gates/1/release", {}),
        (f"{BASE}/tasks/{data['task_id']}/park", {}),
        (f"{BASE}/tasks/{data['task_id']}/resume", {}),
        (f"{BASE}/tasks/{data['task_id']}/cancel", {}),
        (f"{BASE}/tasks/{data['task_id']}/spawn", {"phase": "plan"}),
        (f"{BASE}/pending-area/1/promote", {}),
        (f"{BASE}/pending-area/1/dismiss", {}),
        (f"{BASE}/node/pause", {}),
        (f"{BASE}/node/resume", {}),
    ]
    token, cookie = _csrf(port)
    for path, payload in paths_and_bodies:
        raw = json.dumps(payload).encode("utf-8")
        missing = http_request(
            port, path, method="POST",
            headers={"Cookie": cookie, "Content-Type": "application/json"},
            body=raw,
        )
        _assert_error(missing, 403, "csrf_failed")
        wrong = http_request(
            port, path, method="POST",
            headers={
                "Cookie": cookie,
                "X-Board-CSRF": "not-the-token",
                "Content-Type": "application/json",
            },
            body=raw,
        )
        _assert_error(wrong, 403, "csrf_failed")
        no_cookie = http_request(
            port, path, method="POST",
            headers={"X-Board-CSRF": token, "Content-Type": "application/json"},
            body=raw,
        )
        _assert_error(no_cookie, 403, "csrf_failed")
    # CSRF được kiểm TRƯỚC khi validate thân: thân thiếu base_updated_at vẫn
    # phải ra 403 csrf_failed, không phải 422 (chốt CSRF không bị lỗi DTO che).
    invalid_body = json.dumps(
        {"answers": [{"slot_type": "Q", "slot_id": 1}]}
    ).encode("utf-8")
    covered = http_request(
        port,
        f"{BASE}/tasks/{data['task_id']}/slots:submit",
        method="POST",
        headers={"Cookie": cookie, "Content-Type": "application/json"},
        body=invalid_body,
    )
    _assert_error(covered, 403, "csrf_failed")


@requires_db
def test_idempotency_replay_returns_original_without_double_write(env):
    """Cùng Idempotency-Key -> trả nguyên văn, chỉ một ledger/audit/notice."""
    port = env["port"]
    eng = env["engine"]
    data = env["data"]
    task_id = data["task_id"]
    qa_id = data["qa_id"]
    body = {"answers": [{
        "slot_type": "Q",
        "slot_id": qa_id,
        "slot_ref": "Q1",
        "value": "Idempotent-A",
        "base_updated_at": _slot_base(eng, "qa", "qa_id", qa_id),
    }]}
    key = "idem-key-slots-1"
    first = post(port, f"{BASE}/tasks/{task_id}/slots:submit", body,
                 idempotency_key=key)
    assert first.status == 200, first.text[:300]

    def counts() -> tuple[int, int, int]:
        audit = eng.fetchone(
            "SELECT count(*) AS n FROM audit_trail WHERE entity_id = %s",
            (task_id,),
        )["n"]
        inbox = eng.fetchone(
            "SELECT count(*) AS n FROM inbox WHERE task_id = %s", (task_id,)
        )["n"]
        ledger = eng.fetchone(
            "SELECT count(*) AS n FROM slot_resolutions WHERE task_id = %s",
            (task_id,),
        )["n"]
        return int(audit), int(inbox), int(ledger)

    before = counts()
    replay = post(port, f"{BASE}/tasks/{task_id}/slots:submit", body,
                  idempotency_key=key)
    assert replay.status == 200
    assert replay.json() == first.json()
    assert counts() == before, "replay không được ghi audit/inbox/ledger lần nữa"


# ---------------------------------------------------------------------------
# Gates
# ---------------------------------------------------------------------------


@requires_db
def test_gate_fill_release_and_release_decision(env):
    """Gates: fill-release trả RELEASED; release lần hai bị từ chối nguyên văn."""
    port = env["port"]
    eng = env["engine"]
    task_id = _new_task(eng, "gates")
    try:
        fill = post(
            port,
            f"{BASE}/gates:fill-release",
            {
                "task_id": task_id,
                "gate": "plan-approval",
                "verdict": "APPROVE",
                "decided_by": "human",
            },
        )
        assert fill.status == 200, fill.text[:400]
        body = fill.json()
        assert body["status"] == "RELEASED"
        assert body["gate"] == "plan-approval"
        assert body["verdict"] == "APPROVE"
        assert body["task_id"] == task_id
        decision_id = int(body["decision_id"])
        row = eng.fetchone(
            "SELECT status, verdict, decided_by FROM decisions "
            "WHERE decision_id = %s",
            (decision_id,),
        )
        assert row["status"] == "RELEASED"
        assert row["verdict"] == "APPROVE"
        assert row["decided_by"] == "human"
        inbox = eng.fetchone(
            "SELECT status, message_type FROM inbox WHERE task_id = %s "
            "AND message_type = 'gate_decision' ORDER BY inbox_id DESC LIMIT 1",
            (task_id,),
        )
        assert inbox["status"] == "RELEASED"

        # release lần nữa -> 409 refused, thông điệp nguyên văn của service
        again = post(port, f"{BASE}/gates/{decision_id}/release", {})
        err = _assert_error(again, 409, "refused")
        from workflow_app.human import release_decision

        try:
            release_decision(eng, decision_id)
            expected = None
        except Exception as exc:  # noqa: BLE001
            expected = str(exc)
        assert expected is not None
        assert err["message"] == expected

        # gate / verdict không hợp lệ -> 409 refused nguyên văn
        bad = post(
            port,
            f"{BASE}/gates:fill-release",
            {"task_id": task_id, "gate": "plan-approval", "verdict": "MAYBE"},
        )
        bad_err = _assert_error(bad, 409, "refused")
        assert "MAYBE" in bad_err["message"]

        # decision không tồn tại -> 404 not_found
        missing = post(port, f"{BASE}/gates/999999999/release", {})
        _assert_error(missing, 404, "not_found")
        # decision_id không phải số -> 422 validation_error
        _assert_error(
            post(port, f"{BASE}/gates/not-an-int/release", {}),
            422,
            "validation_error",
        )
    finally:
        _drop_task(eng, task_id)


# ---------------------------------------------------------------------------
# park / resume / cancel
# ---------------------------------------------------------------------------


@requires_db
def test_park_refused_while_claim_live_then_resume(env):
    """Park bị từ chối khi có claim sống (nguyên văn); resume trả trạng thái."""
    port = env["port"]
    eng = env["engine"]
    data = env["data"]
    task_id = _new_task(eng, "park")
    worker = data["worker"]
    eng.execute(
        "UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
        (now_epoch(), worker),
    )
    try:
        parked = post(port, f"{BASE}/tasks/{task_id}/park", {})
        assert parked.status == 200, parked.text[:300]
        assert parked.json()["status"] == "ON_STALE"
        assert parked.json()["previous_status"] == "IN_PROGRESS"
        assert parked.json()["task_id"] == task_id
        resumed = post(port, f"{BASE}/tasks/{task_id}/resume", {})
        assert resumed.status == 200, resumed.text[:300]
        assert resumed.json()["status"] == "IN_PROGRESS"
        assert resumed.json()["previous_status"] == "ON_STALE"

        eng.execute(
            "INSERT INTO claims (task_id, worker_id, phase, status) "
            "VALUES (%s, %s, 'plan', 'DECLARED')",
            (task_id, worker),
        )
        refused = post(port, f"{BASE}/tasks/{task_id}/park", {})
        err = _assert_error(refused, 409, "refused")
        from workflow_app.stale import park_task as stale_park

        try:
            stale_park(eng, task_id, actor="human")
            expected = None
        except Exception as exc:  # noqa: BLE001
            expected = str(exc)
        assert expected is not None
        assert err["message"] == expected
        assert "live claim" in err["message"]
    finally:
        eng.execute("DELETE FROM claims WHERE task_id = %s", (task_id,))
        _drop_task(eng, task_id)


@requires_db
def test_cancel_is_human_override_and_blocks_other_commands(env):
    """Cancel → CANCEL, audit; mọi lệnh khác trên task CANCEL bị từ chối."""
    port = env["port"]
    eng = env["engine"]
    data = env["data"]
    cancelled = data["cancel_task_id"]
    # slots:submit trên task đã cancel -> refused
    refused = post(
        port,
        f"{BASE}/tasks/{cancelled}/slots:submit",
        {"answers": [{
            "slot_type": "Q", "slot_id": 1, "value": "x", "base_updated_at": 1,
        }]},
    )
    err = _assert_error(refused, 409, "refused")
    assert "CANCEL" in err["message"]
    for path, body in [
        (f"{BASE}/tasks/{cancelled}/park", {}),
        (f"{BASE}/tasks/{cancelled}/resume", {}),
        (f"{BASE}/tasks/{cancelled}/spawn", {"phase": "plan"}),
        (f"{BASE}/gates:fill-release",
         {"task_id": cancelled, "gate": "plan-approval", "verdict": "APPROVE"}),
    ]:
        _assert_error(post(port, path, body), 409, "refused")

    # cancel với evidence tường minh -> 200 CANCEL, audited, notice
    task_id = _new_task(eng, "cancel-me")
    try:
        result = post(
            port,
            f"{BASE}/tasks/{task_id}/cancel",
            {"evidence": "test human cancel order"},
        )
        assert result.status == 200, result.text[:400]
        assert result.json()["status"] == "CANCEL"
        assert result.json()["previous_status"] == "IN_PROGRESS"
        row = eng.fetchone(
            "SELECT status FROM tasks WHERE task_id = %s", (task_id,)
        )
        assert row["status"] == "CANCEL"
        audit = eng.fetchall(
            "SELECT action FROM audit_trail WHERE entity = 'task' "
            "AND entity_id = %s ORDER BY audit_id DESC LIMIT 10",
            (task_id,),
        )
        assert any(
            "transition:cancel" in str(a["action"])
            and "test human cancel order" in str(a["action"])
            for a in audit
        ), audit
        notice = eng.fetchone(
            "SELECT notice_type FROM notices WHERE task_id = %s "
            "AND notice_type = 'task_cancelled'",
            (task_id,),
        )
        assert notice is not None
        # sau cancel, lệnh khác bị từ chối
        _assert_error(
            post(port, f"{BASE}/tasks/{task_id}/park", {}), 409, "refused"
        )
    finally:
        _drop_task(eng, task_id)

    # cancel mặc định không có evidence -> dùng "human board cancel"
    other = _new_task(eng, "cancel-default")
    try:
        default = post(port, f"{BASE}/tasks/{other}/cancel", {})
        assert default.status == 200, default.text[:400]
        assert default.json()["status"] == "CANCEL"
        audit = eng.fetchall(
            "SELECT action FROM audit_trail WHERE entity = 'task' "
            "AND entity_id = %s ORDER BY audit_id DESC LIMIT 5",
            (other,),
        )
        assert any(
            "human board cancel" in str(a["action"]) for a in audit
        ), audit
    finally:
        _drop_task(eng, other)


# ---------------------------------------------------------------------------
# spawn
# ---------------------------------------------------------------------------


@requires_db
def test_spawn_db_intent_paused_refusal_and_duplicate_block(env):
    """Spawn: ghi ý định DB (notice spawn); paused/duplicate từ chối nguyên văn."""
    port = env["port"]
    eng = env["engine"]
    task_id = _new_task(eng, "spawn")
    set_node_paused(eng, NODE, False, "human")
    try:
        ok = post(port, f"{BASE}/tasks/{task_id}/spawn", {"phase": "plan"})
        assert ok.status == 200, ok.text[:400]
        body = ok.json()
        assert body["task_id"] == task_id
        assert body["phase"] == "plan"
        assert body["role"] == "worker"
        assert body["spawned"] is True
        assert body["area_id"] == implicit_area(PROJECT)
        assert body["notice_id"] is not None
        notice = eng.fetchone(
            "SELECT notice_type, recipient_role, is_pending, body FROM notices "
            "WHERE notice_id = %s",
            (body["notice_id"],),
        )
        assert notice["notice_type"] == "spawn"
        assert notice["recipient_role"] == "worker"
        assert notice["is_pending"] is True
        assert json.loads(notice["body"])["target_node_id"] == NODE

        # duplicate spawn -> 409 refused, thông điệp nguyên văn của service
        dup = post(port, f"{BASE}/tasks/{task_id}/spawn", {"phase": "plan"})
        dup_err = _assert_error(dup, 409, "refused")
        assert dup_err["message"] == (
            f"duplicate spawn blocked: a spawn notice for task {task_id!r} "
            "phase 'plan' is still pending"
        )

        # phase không thuộc form -> 409 refused
        bad_phase = post(port, f"{BASE}/tasks/{task_id}/spawn", {"phase": "nope"})
        bad_err = _assert_error(bad_phase, 409, "refused")
        assert "nope" in bad_err["message"]

        # node paused -> spawn bị từ chối, nhưng human action (park/resume) đi tiếp
        set_node_paused(eng, NODE, True, "human")
        paused = post(port, f"{BASE}/tasks/{task_id}/spawn", {"phase": "plan"})
        err = _assert_error(paused, 409, "refused")
        assert err["message"].startswith(f"node {NODE!r} is paused")
        assert "spawn is refused while the node is paused" in err["message"]

        parked = post(port, f"{BASE}/tasks/{task_id}/park", {})
        assert parked.status == 200, parked.text[:300]
        assert parked.json()["status"] == "ON_STALE"
        resumed = post(port, f"{BASE}/tasks/{task_id}/resume", {})
        assert resumed.status == 200, resumed.text[:300]
        assert resumed.json()["status"] == "IN_PROGRESS"
    finally:
        set_node_paused(eng, NODE, False, "human")
        _drop_task(eng, task_id)


# ---------------------------------------------------------------------------
# pending area
# ---------------------------------------------------------------------------


@requires_db
def test_pending_promote_and_dismiss(env):
    """Pending: dismiss trả {pending_id, state, status}; promote tạo task."""
    port = env["port"]
    eng = env["engine"]
    item = add_pending(
        eng, PREFIX + "p1", source="plane", author="plane", project_id=PROJECT
    )
    pending_id = int(item["pending_id"])
    promoted_task_id: str | None = None
    try:
        dismissed = post(port, f"{BASE}/pending-area/{pending_id}/dismiss", {})
        assert dismissed.status == 200, dismissed.text[:400]
        body = dismissed.json()
        assert body["pending_id"] == pending_id
        assert body["state"] == "DISMISSED"
        assert body["status"] == "DISMISSED"
        row = eng.fetchone(
            "SELECT state FROM pending_items WHERE pending_id = %s",
            (pending_id,),
        )
        assert row["state"] == "DISMISSED"
        # quyết định khác trên item terminal -> refused nguyên văn
        err = _assert_error(
            post(port, f"{BASE}/pending-area/{pending_id}/promote", {}),
            409,
            "refused",
        )
        assert "DISMISSED" in err["message"]

        item2 = add_pending(
            eng, PREFIX + "p2", source="plane", author="plane", project_id=PROJECT
        )
        new_id = int(item2["pending_id"])
        promoted = post(
            port, f"{BASE}/pending-area/{new_id}/promote", {"project_id": PROJECT}
        )
        assert promoted.status == 200, promoted.text[:400]
        pbody = promoted.json()
        assert pbody["pending_id"] == new_id
        assert pbody["state"] == "PROMOTED"
        assert pbody["status"] == "PROMOTED"
        assert pbody["task_id"]
        promoted_task_id = pbody["task_id"]
        task = eng.fetchone(
            "SELECT task_id, project_id, status, phase FROM tasks "
            "WHERE task_id = %s",
            (promoted_task_id,),
        )
        assert task is not None
        assert task["project_id"] == PROJECT
        assert task["phase"] == "intake"
        eng.execute(
            "DELETE FROM pending_items WHERE pending_id = %s", (new_id,)
        )
    finally:
        eng.execute(
            "DELETE FROM pending_items WHERE pending_id = %s", (pending_id,)
        )
        if promoted_task_id:
            _drop_task(eng, promoted_task_id)


# ---------------------------------------------------------------------------
# node pause / resume
# ---------------------------------------------------------------------------


@requires_db
def test_node_pause_and_resume_roundtrip(env):
    """Node pause/resume: node_id server-derived; trạng thái trả như dashboard."""
    port = env["port"]
    eng = env["engine"]
    set_node_paused(eng, NODE, False, "human")
    try:
        paused = post(port, f"{BASE}/node/pause", {})
        assert paused.status == 200, paused.text[:400]
        body = paused.json()
        assert body["node_id"] == NODE
        assert body["paused"] is True
        assert "counts" in body and "agents" in body
        assert isinstance(body["clean"], bool)
        row = eng.fetchone(
            "SELECT paused FROM nodes WHERE node_id = %s", (NODE,)
        )
        assert row["paused"] is True
        dashboard = http_request(port, f"{BASE}/dashboard")
        assert dashboard.status == 200
        assert dashboard.json()["node_pause"]["paused"] is True
        resumed = post(port, f"{BASE}/node/resume", {})
        assert resumed.status == 200, resumed.text[:400]
        assert resumed.json()["paused"] is False
        assert resumed.json()["node_id"] == NODE
        row = eng.fetchone(
            "SELECT paused FROM nodes WHERE node_id = %s", (NODE,)
        )
        assert row["paused"] is False
    finally:
        set_node_paused(eng, NODE, False, "human")


@requires_db
def test_actor_and_node_never_taken_from_body(env):
    """Thân yêu cầu không được đặt actor/role/node: server tự đặt human + node cục bộ."""
    port = env["port"]
    eng = env["engine"]
    data = env["data"]
    set_node_paused(eng, NODE, False, "human")
    try:
        result = post(
            port,
            f"{BASE}/node/pause",
            {"node_id": "evil-node", "actor": "plane", "role": "plane"},
        )
        assert result.status == 200, result.text[:300]
        assert result.json()["node_id"] == NODE
        assert eng.fetchone(
            "SELECT paused FROM nodes WHERE node_id = %s", (NODE,)
        )["paused"] is True
        qa_id = data["qa_id"]
        submitted = post(
            port,
            f"{BASE}/tasks/{data['task_id']}/slots:submit",
            {
                "actor": "plane",
                "role": "plane",
                "answers": [{
                    "slot_type": "Q",
                    "slot_id": qa_id,
                    "value": "human-owned",
                    "base_updated_at": _slot_base(eng, "qa", "qa_id", qa_id),
                    "actor": "plane",
                }],
            },
        )
        assert submitted.status == 200, submitted.text[:300]
        row = eng.fetchone(
            "SELECT filled_by FROM qa WHERE qa_id = %s", (qa_id,)
        )
        assert row["filled_by"] == "human"
    finally:
        set_node_paused(eng, NODE, False, "human")


def test_pause_without_node_id_returns_node_not_registered(tmp_path):
    """Node chưa cài (không có node_id) -> 409 node_not_registered (hợp đồng §2)."""
    run_dir = tmp_path / "run-no-node"
    srv = start_server(
        lambda port: create_app(make_config(run_dir, port), port=port)
    )
    try:
        token = srv.app.state.csrf_token
        csrf = (token, f"board_csrf={token}")
        for path in (f"{BASE}/node/pause", f"{BASE}/node/resume"):
            result = post(srv.port, path, {}, csrf=csrf)
            body = _assert_error(result, 409, "node_not_registered")
            assert "no node_id on this node" in body["message"]
    finally:
        srv.close()


# ---------------------------------------------------------------------------
# 404 / 422 / 503
# ---------------------------------------------------------------------------


@requires_db
def test_unknown_task_returns_404(env):
    port = env["port"]
    for path, body in [
        (f"{BASE}/tasks/{PREFIX}missing/park", {}),
        (f"{BASE}/tasks/{PREFIX}missing/resume", {}),
        (f"{BASE}/tasks/{PREFIX}missing/cancel", {}),
        (f"{BASE}/tasks/{PREFIX}missing/spawn", {"phase": "plan"}),
        (f"{BASE}/tasks/{PREFIX}missing/slots:submit",
         {"answers": [{"slot_type": "Q", "slot_id": 1, "value": "x",
                       "base_updated_at": 1}]}),
        (f"{BASE}/gates:fill-release",
         {"task_id": PREFIX + "missing", "gate": "plan-approval",
          "verdict": "APPROVE"}),
    ]:
        result = post(port, path, body)
        _assert_error(result, 404, "not_found")


@pytest.mark.parametrize(
    "path,payload",
    [
        ("/tasks/t/slots:submit", {"answers": [{"slot_type": "Q", "slot_id": 1}]}),
        ("/tasks/t/slots:submit", {"answers": "not-a-list"}),
        ("/tasks/t/spawn", {}),
        ("/gates/not-an-int/release", {}),
    ],
)
@requires_db
def test_bad_body_returns_422(env, path, payload):
    port = env["port"]
    result = post(port, f"{BASE}{path}", payload)
    body = _assert_error(result, 422, "validation_error")
    assert body["details"]["fields"]


@requires_db
def test_db_down_returns_503_and_nothing_recorded(tmp_path):
    """DB unreachable -> 503 db_unavailable fail-closed."""
    def fail_engine(_dsn: str):
        raise ConnectionError("simulated central DB down")

    srv = build_server(tmp_path, engine_factory=fail_engine)
    try:
        # bootstrap cũng 503 với engine hỏng -> lấy token qua app.state
        token = srv.app.state.csrf_token
        cookie = f"board_csrf={token}"
        probe = post(
            srv.port,
            f"{BASE}/tasks/{PREFIX}main/park",
            {},
            csrf=(token, cookie),
        )
        body = _assert_error(probe, 503, "db_unavailable")
        assert body["message"]
        full = post(
            srv.port,
            f"{BASE}/tasks/{PREFIX}main/slots:submit",
            {"answers": [{"slot_type": "Q", "slot_id": 1, "value": "x",
                          "base_updated_at": 1}]},
            csrf=(token, cookie),
        )
        _assert_error(full, 503, "db_unavailable")
    finally:
        srv.close()


def test_not_endpoints_absent(tmp_path):
    """Các đường dẫn KHÔNG được là endpoint (claim/transition/...; areas:add 7.1)."""
    app = create_app(make_config(tmp_path, 18899), port=18899)
    paths = set(app.openapi()["paths"])
    forbidden = [
        "claim", "transition", "grant", "ratify", "override", "skip",
        "areas:add",
    ]
    for path in paths:
        for token in forbidden:
            assert token not in path, (path, token)
    for expected in (
        f"{BASE}/projects:register",
        f"{BASE}/projects/{{project_id}}/guard:install",
        f"{BASE}/settings/mcp:register",
        f"{BASE}/helpers:bind",
        f"{BASE}/helpers:unbind",
    ):
        assert expected in paths, expected
