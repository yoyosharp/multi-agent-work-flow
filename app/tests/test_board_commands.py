"""Phase 1 board_views command-service tests.

Pure tests cover explicit human caller enforcement, one-transaction
structure, the spawn DB-intent/process split, and helper OS checks outside
the transaction. DB-backed tests cover Qn/Fn/Dn slot writes, skips, stale
whole-batch rollback, mid-batch rollback, DB-down fail-closed, and every
non-slot board command.
"""

from __future__ import annotations

import inspect
import json

import pytest

from workflow_app import board as board_mod
from workflow_app import board_views as bv
from workflow_app.board_views import commands as cmdmod
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.human import fill_decision
from workflow_app.pause import is_node_paused
from workflow_app.plane import create_task, request_review
from workflow_app.roles import bind_helper as roles_bind_helper
from workflow_app.roles import declare_role
from workflow_app.roles import force_deregister
from workflow_app.stale import park_task as stale_park_task
from workflow_app.worker import ask_qa, record_review

PROJECT = "test-bcmd-project"
NODE = "test-bcmd-node"
PREFIX = "test-bcmd-"

COMMAND_NAMES = [
    "submit_slots",
    "fill_gate",
    "release_gate",
    "park_task",
    "resume_task",
    "cancel_task",
    "spawn_worker",
    "deregister_agent",
    "add_pending",
    "decide_pending",
    "set_node_pause",
    "pause_node",
    "resume_node",
    "bind_helper",
    "unbind_helper",
]


class _ExplodingEngine:
    touched = False

    def __getattr__(self, name: str):
        self.touched = True
        raise AssertionError(f"engine touched before caller check: {name}")


def test_all_commands_require_explicit_human_caller_without_engine_access():
    engine = _ExplodingEngine()
    cases = [
        ("submit_slots", lambda c: bv.submit_slots(engine, c, bv.SlotSubmitInput(task_id="t"))),
        ("fill_gate", lambda c: bv.fill_gate(engine, c, bv.GateFillInput(task_id="t", gate="g", verdict="v"))),
        ("release_gate", lambda c: bv.release_gate(engine, c, bv.GateReleaseInput(decision_id=1))),
        ("park_task", lambda c: bv.park_task(engine, c, bv.TaskIdInput(task_id="t"))),
        ("resume_task", lambda c: bv.resume_task(engine, c, bv.TaskIdInput(task_id="t"))),
        ("cancel_task", lambda c: bv.cancel_task(engine, c, bv.CancelTaskInput(task_id="t"))),
        ("spawn_worker", lambda c: bv.spawn_worker(engine, c, bv.SpawnWorkerInput(task_id="t", phase="p"))),
        ("deregister_agent", lambda c: bv.deregister_agent(engine, c, bv.DeregisterAgentInput(agent_id="a"))),
        ("add_pending", lambda c: bv.add_pending(engine, c, bv.PendingAddInput(body="x"))),
        ("decide_pending", lambda c: bv.decide_pending(engine, c, bv.PendingDecideInput(pending_id=1, decision="hold"))),
        ("set_node_pause", lambda c: bv.set_node_pause(engine, c, bv.NodePauseInput(paused=True, node_id="n"))),
        ("pause_node", lambda c: bv.pause_node(engine, c)),
        ("resume_node", lambda c: bv.resume_node(engine, c)),
        ("bind_helper", lambda c: bv.bind_helper(engine, c, bv.HelperBindInput(pid=1, harness="codex", project_id="p"))),
        ("unbind_helper", lambda c: bv.unbind_helper(engine, c, bv.HelperUnbindInput(pid=1))),
    ]
    for name, call in cases:
        with pytest.raises(bv.BoardAccessRefused):
            call(bv.declared_agent_caller("agent-1"))
        assert engine.touched is False, name
        with pytest.raises(bv.BoardAccessRefused):
            call(None)
        assert engine.touched is False, name


def test_commands_use_one_transaction_and_never_launch_processes():
    src = inspect.getsource(cmdmod)
    assert src.count("with engine.transaction():") >= 2
    assert "subprocess" not in src and "Popen" not in src
    assert "terminate_process_tree" not in src
    submit_src = inspect.getsource(cmdmod.submit_slots)
    assert "with engine.transaction():" in submit_src
    single_src = inspect.getsource(cmdmod._run_single)
    assert "with engine.transaction():" in single_src
    for name in (
        "fill_gate",
        "release_gate",
        "park_task",
        "resume_task",
        "cancel_task",
        "spawn_worker",
        "deregister_agent",
        "add_pending",
        "decide_pending",
        "set_node_pause",
        "unbind_helper",
    ):
        fn_src = inspect.getsource(getattr(cmdmod, name))
        assert "_run_single(" in fn_src, name
    spawn_src = inspect.getsource(cmdmod.spawn_worker)
    assert "spawn(" in spawn_src and "adapters" not in spawn_src


def test_helper_os_checks_stay_outside_db_transaction():
    bind_src = inspect.getsource(cmdmod.bind_helper)
    assert "engine.transaction()" not in bind_src
    roles_src = inspect.getsource(roles_bind_helper)
    tx_index = roles_src.index("with engine.transaction():")
    for check in (
        "pid_alive(",
        "proc_cmdline(",
        "is_agent_cmd(",
        "process_start_time(",
    ):
        assert roles_src.index(check) < tx_index, check
    dereg_src = inspect.getsource(force_deregister)
    assert "with engine.transaction():" in dereg_src
    assert "terminate_process_tree" not in dereg_src


# --- DB-backed command tests ------------------------------------------------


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


def _cleanup(engine) -> None:
    for table in TASK_TABLES:
        try:
            engine.execute(
                f"DELETE FROM {table} WHERE task_id LIKE %s", (PREFIX + "%",)
            )
        except Exception:
            pass
    statements = [
        (
            "DELETE FROM pending_items WHERE project_id = %s OR body LIKE %s",
            (PROJECT, PREFIX + "%"),
        ),
        (
            "DELETE FROM agents WHERE task_id LIKE %s OR node_id = %s "
            "OR agent_id LIKE %s",
            (PREFIX + "%", NODE, PREFIX + "%"),
        ),
        ("DELETE FROM tasks WHERE task_id LIKE %s", (PREFIX + "%",)),
        ("DELETE FROM project_locations WHERE project_id = %s", (PROJECT,)),
        ("DELETE FROM nodes WHERE node_id = %s", (NODE,)),
        ("DELETE FROM projects WHERE project_id = %s", (PROJECT,)),
    ]
    for sql, params in statements:
        try:
            engine.execute(sql, params)
        except Exception:
            pass


@pytest.fixture()
def engine():
    eng = connect(load_config().db_dsn)
    eng.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING",
        (PROJECT, PROJECT),
    )
    eng.execute(
        "INSERT INTO nodes (node_id, created_at) VALUES (%s, %s) "
        "ON CONFLICT (node_id) DO NOTHING",
        (NODE, now_epoch()),
    )
    yield eng
    _cleanup(eng)
    eng.close()


def _task(engine, suffix: str, form_id: str = "feature") -> dict:
    task_id = PREFIX + suffix
    return create_task(
        engine, form_id, f"test {task_id}", PROJECT, task_id=task_id
    )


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


@requires_db
def test_submit_slots_qn_success_notice_ledger_audit_and_resume(engine):
    task_id = PREFIX + "qn"
    _task(engine, "qn")
    worker = _worker(engine, task_id, 992101)
    qa = ask_qa(
        engine,
        task_id,
        "which colour?",
        agent_id=worker,
        slot_ref="1",
        human_trigger="human-only-info",
    )
    stale_park_task(engine, task_id, actor="human")
    result = bv.submit_slots(
        engine,
        bv.human_caller(),
        bv.SlotSubmitInput(
            task_id=task_id,
            answers=[
                bv.SlotAnswerInput(
                    slot_type="Q", slot_id=qa["qa_id"], value="blue"
                )
            ],
        ),
    )
    assert len(result.applied) == 1 and result.skipped == []
    assert result.applied[0]["slot_type"] == "Q"
    assert result.applied[0]["value"] == "blue"
    assert result.task_status == "PLANNED"

    task = engine.fetchone(
        "SELECT status, last_action_at FROM tasks WHERE task_id = %s",
        (task_id,),
    )
    assert task["status"] == "PLANNED" and task["last_action_at"] is not None
    row = engine.fetchone(
        "SELECT answer, status, filled_by FROM qa WHERE qa_id = %s",
        (qa["qa_id"],),
    )
    assert row == {"answer": "blue", "status": "ANSWERED", "filled_by": "human"}

    inbox = engine.fetchall(
        "SELECT message_type, status, body FROM inbox WHERE task_id = %s "
        "ORDER BY inbox_id",
        (task_id,),
    )
    qa_inbox = [item for item in inbox if item["message_type"] == "qa_answer"]
    assert qa_inbox and qa_inbox[-1]["status"] == "RELEASED"
    body = json.loads(qa_inbox[-1]["body"])
    assert body["qa_id"] == qa["qa_id"] and body["answer"] == "blue"

    resolution = engine.fetchone(
        "SELECT slot_type, resolution, resolved_by, author, filled_by "
        "FROM slot_resolutions WHERE task_id = %s AND slot_type = 'Q'",
        (task_id,),
    )
    assert resolution["resolution"] == "blue"
    assert resolution["resolved_by"] == "human"
    assert resolution["filled_by"] == "human"
    # Legacy ledger ref for Qn is the raw qa_id (board.py parity); the
    # slot_author lookup is left exactly as legacy produced it.
    assert resolution["author"] is None

    audits = [
        row["action"]
        for row in engine.fetchall(
            "SELECT action FROM audit_trail WHERE entity = 'task' "
            "AND entity_id = %s",
            (task_id,),
        )
    ]
    assert "slots:submit" in audits
    assert any(
        action.startswith("slot:Q") and action.endswith(":human-fill")
        for action in audits
    )

    skipped = bv.submit_slots(
        engine,
        bv.human_caller(),
        bv.SlotSubmitInput(
            task_id=task_id,
            answers=[
                bv.SlotAnswerInput(
                    slot_type="Q", slot_id=qa["qa_id"], value="blue"
                ),
                bv.SlotAnswerInput(
                    slot_type="Q", slot_id=qa["qa_id"] + 999999, value="x"
                ),
                bv.SlotAnswerInput(
                    slot_type="Q", slot_id=qa["qa_id"], value="   "
                ),
                bv.SlotAnswerInput(slot_type="Z", slot_id=1, value="x"),
            ],
        ),
    )
    assert skipped.applied == []
    assert {item["reason"] for item in skipped.skipped} >= {
        "unchanged",
        "missing",
        "empty",
        "unknown_slot_type",
    }
    count = engine.fetchone(
        "SELECT COUNT(*) AS n FROM slot_resolutions WHERE task_id = %s",
        (task_id,),
    )
    assert count["n"] == 1


@requires_db
def test_submit_slots_fn_defer_records_waiver_and_ledger(engine):
    task_id = PREFIX + "fn"
    _task(engine, "fn")
    slot = request_review(
        engine,
        task_id,
        "plan-review",
        base_commit="aaa111",
        head_commit="bbb222",
    )
    record_review(
        engine,
        slot["review_id"],
        "FAIL",
        [{"finding": "F1", "text": "needs proof", "severity": "major"}],
        run_id="run-fn",
    )
    review = engine.fetchone(
        "SELECT findings FROM reviews WHERE review_id = %s",
        (slot["review_id"],),
    )
    findings = json.loads(review["findings"])
    assert findings[0]["author"] == "review-subagent:run-fn"
    assert findings[0]["filled_by"] is None

    result = bv.submit_slots(
        engine,
        bv.human_caller(),
        bv.SlotSubmitInput(
            task_id=task_id,
            answers=[
                bv.SlotAnswerInput(
                    slot_type="F",
                    slot_id=slot["review_id"],
                    finding_ref="F1",
                    value="DEFER",
                )
            ],
        ),
    )
    assert len(result.applied) == 1
    assert result.applied[0]["slot_type"] == "F"
    assert result.applied[0]["slot_ref"] == "F1"
    updated = json.loads(
        engine.fetchone(
            "SELECT findings FROM reviews WHERE review_id = %s",
            (slot["review_id"],),
        )["findings"]
    )
    assert updated[0]["verdict"] == "DEFER"
    assert updated[0]["filled_by"] == "human"
    waiver = engine.fetchone(
        "SELECT gate, verdict, status, decided_by FROM decisions "
        "WHERE task_id = %s AND gate = %s",
        (task_id, f"waive:{slot['review_id']}:F1"),
    )
    assert waiver is not None and waiver["verdict"] == "WAIVE"
    assert waiver["status"] == "RELEASED" and waiver["decided_by"] == "human"
    ledger = engine.fetchone(
        "SELECT slot_type, slot_ref, resolution, resolved_by, author, filled_by "
        "FROM slot_resolutions WHERE task_id = %s AND slot_type = 'F'",
        (task_id,),
    )
    assert ledger["slot_ref"] == f"{slot['review_id']}_0"
    assert ledger["resolution"] == "DEFER" and ledger["resolved_by"] == "human"
    # Legacy ledger ref for Fn is the raw "<review_id>_<index>" key.
    assert ledger["author"] is None
    assert ledger["filled_by"] == "human"


@requires_db
def test_submit_slots_fn_batch_fix_and_defer_both_persist(engine):
    """Hai câu Fn trong cùng một batch phải áp dụng tuần tự trên bản sao
    findings đang tiến hoá: FIX và DEFER đều được ghi, waiver chỉ cho DEFER."""
    task_id = PREFIX + "fnbatch"
    _task(engine, "fnbatch")
    slot = request_review(
        engine,
        task_id,
        "plan-review",
        base_commit="aaa111",
        head_commit="bbb222",
    )
    record_review(
        engine,
        slot["review_id"],
        "FAIL",
        [
            {"finding": "F1", "text": "needs proof", "severity": "major"},
            {"finding": "F2", "text": "needs naming", "severity": "minor"},
        ],
        run_id="run-fnbatch",
    )
    result = bv.submit_slots(
        engine,
        bv.human_caller(),
        bv.SlotSubmitInput(
            task_id=task_id,
            answers=[
                bv.SlotAnswerInput(
                    slot_type="F",
                    slot_id=slot["review_id"],
                    finding_ref="F1",
                    value="FIX",
                ),
                bv.SlotAnswerInput(
                    slot_type="F",
                    slot_id=slot["review_id"],
                    finding_ref="F2",
                    value="DEFER",
                ),
            ],
        ),
    )
    assert [(a["slot_type"], a["slot_ref"], a["value"]) for a in result.applied] == [
        ("F", "F1", "FIX"),
        ("F", "F2", "DEFER"),
    ]
    updated = json.loads(
        engine.fetchone(
            "SELECT findings FROM reviews WHERE review_id = %s",
            (slot["review_id"],),
        )["findings"]
    )
    assert [finding["verdict"] for finding in updated] == ["FIX", "DEFER"]
    assert [finding["filled_by"] for finding in updated] == ["human", "human"]
    waivers = engine.fetchall(
        "SELECT gate, verdict, status, decided_by FROM decisions "
        "WHERE task_id = %s AND gate LIKE %s",
        (task_id, f"waive:{slot['review_id']}:%"),
    )
    assert len(waivers) == 1
    assert waivers[0]["gate"] == f"waive:{slot['review_id']}:F2"
    assert waivers[0]["verdict"] == "WAIVE"
    assert waivers[0]["status"] == "RELEASED"
    assert waivers[0]["decided_by"] == "human"
    ledger = engine.fetchall(
        "SELECT slot_ref, resolution FROM slot_resolutions "
        "WHERE task_id = %s AND slot_type = 'F' ORDER BY resolution",
        (task_id,),
    )
    assert [(row["resolution"], row["slot_ref"]) for row in ledger] == [
        ("DEFER", f"{slot['review_id']}_1"),
        ("FIX", f"{slot['review_id']}_0"),
    ]


@requires_db
def test_submit_slots_dn_fill_release_and_unchanged_skip(engine):
    task_id = PREFIX + "dn"
    _task(engine, "dn")
    held = fill_decision(engine, task_id, "plan-approval", "APPROVE")
    assert held["status"] == "HELD"
    result = bv.submit_slots(
        engine,
        bv.human_caller(),
        bv.SlotSubmitInput(
            task_id=task_id,
            answers=[
                bv.SlotAnswerInput(
                    slot_type="D",
                    slot_id=held["decision_id"],
                    value="REJECT",
                )
            ],
        ),
    )
    assert len(result.applied) == 1
    assert result.applied[0]["value"] == "REJECT"
    newest = engine.fetchone(
        "SELECT decision_id, verdict, status, decided_by FROM decisions "
        "WHERE task_id = %s AND gate = 'plan-approval' "
        "ORDER BY decision_id DESC LIMIT 1",
        (task_id,),
    )
    assert newest["decision_id"] != held["decision_id"]
    assert newest["verdict"] == "REJECT" and newest["status"] == "RELEASED"
    assert newest["decided_by"] == "human"

    held2 = fill_decision(engine, task_id, "charter-gate", "proceed")
    unchanged = bv.submit_slots(
        engine,
        bv.human_caller(),
        bv.SlotSubmitInput(
            task_id=task_id,
            answers=[
                bv.SlotAnswerInput(
                    slot_type="D",
                    slot_id=held2["decision_id"],
                    value="proceed",
                )
            ],
        ),
    )
    assert unchanged.applied == []
    assert unchanged.skipped[0]["reason"] == "unchanged"


@requires_db
def test_submit_slots_stale_whole_batch_zero_writes(engine):
    task_id = PREFIX + "stale"
    _task(engine, "stale")
    worker = _worker(engine, task_id, 992104)
    qa = ask_qa(
        engine,
        task_id,
        "preference?",
        agent_id=worker,
        slot_ref="1",
        human_trigger="human-only-info",
    )
    decision = fill_decision(engine, task_id, "charter-gate", "proceed")
    qa_row = engine.fetchone(
        "SELECT updated_at FROM qa WHERE qa_id = %s", (qa["qa_id"],)
    )
    dec_row = engine.fetchone(
        "SELECT updated_at FROM decisions WHERE decision_id = %s",
        (decision["decision_id"],),
    )
    stale_base = int(dec_row["updated_at"] or 0) + 12345
    with pytest.raises(bv.StaleSlotError) as excinfo:
        bv.submit_slots(
            engine,
            bv.human_caller(),
            bv.SlotSubmitInput(
                task_id=task_id,
                answers=[
                    bv.SlotAnswerInput(
                        slot_type="Q",
                        slot_id=qa["qa_id"],
                        value="blue",
                        base_updated_at=int(qa_row["updated_at"] or 0),
                    ),
                    bv.SlotAnswerInput(
                        slot_type="D",
                        slot_id=decision["decision_id"],
                        value="proceed",
                        base_updated_at=stale_base,
                    ),
                ],
            ),
        )
    error = excinfo.value
    assert error.slot_ref == "D1"
    assert error.current_value == "proceed"
    assert error.details["slot_ref"] == "D1"
    assert "changed since this screen loaded" in str(error)
    qa_after = engine.fetchone(
        "SELECT answer, status FROM qa WHERE qa_id = %s", (qa["qa_id"],)
    )
    assert qa_after == {"answer": None, "status": "OPEN"}
    inbox_count = engine.fetchone(
        "SELECT COUNT(*) AS n FROM inbox WHERE task_id = %s "
        "AND message_type = 'qa_answer'",
        (task_id,),
    )
    assert inbox_count["n"] == 0
    ledger_count = engine.fetchone(
        "SELECT COUNT(*) AS n FROM slot_resolutions WHERE task_id = %s",
        (task_id,),
    )
    assert ledger_count["n"] == 0


@requires_db
def test_submit_slots_mid_batch_failure_rolls_back(engine):
    task_id = PREFIX + "rollback"
    _task(engine, "rollback")
    worker = _worker(engine, task_id, 992105)
    qa = ask_qa(
        engine,
        task_id,
        "preference?",
        agent_id=worker,
        slot_ref="1",
        human_trigger="human-only-info",
    )
    bad = engine.fetchone(
        "INSERT INTO decisions (task_id, gate, verdict, decided_by, status, "
        "phase, created_at, created_by) VALUES (%s, 'no-such-gate', 'old', "
        "'human', 'HELD', 'intake', %s, 'human') RETURNING decision_id",
        (task_id, now_epoch()),
    )
    with pytest.raises(bv.BoardCommandRefused):
        bv.submit_slots(
            engine,
            bv.human_caller(),
            bv.SlotSubmitInput(
                task_id=task_id,
                answers=[
                    bv.SlotAnswerInput(
                        slot_type="Q", slot_id=qa["qa_id"], value="blue"
                    ),
                    bv.SlotAnswerInput(
                        slot_type="D", slot_id=bad["decision_id"], value="new"
                    ),
                ],
            ),
        )
    qa_after = engine.fetchone(
        "SELECT answer, status FROM qa WHERE qa_id = %s", (qa["qa_id"],)
    )
    assert qa_after == {"answer": None, "status": "OPEN"}
    assert (
        engine.fetchone(
            "SELECT COUNT(*) AS n FROM inbox WHERE task_id = %s "
            "AND message_type = 'qa_answer'",
            (task_id,),
        )["n"]
        == 0
    )
    assert (
        engine.fetchone(
            "SELECT COUNT(*) AS n FROM slot_resolutions WHERE task_id = %s",
            (task_id,),
        )["n"]
        == 0
    )
    assert (
        engine.fetchone(
            "SELECT COUNT(*) AS n FROM audit_trail WHERE entity = 'task' "
            "AND entity_id = %s AND action = 'slots:submit'",
            (task_id,),
        )["n"]
        == 0
    )


@requires_db
def test_submit_slots_db_down_fail_closed(engine):
    task_id = PREFIX + "down"
    _task(engine, "down")
    worker = _worker(engine, task_id, 992106)
    qa = ask_qa(
        engine,
        task_id,
        "preference?",
        agent_id=worker,
        slot_ref="1",
        human_trigger="human-only-info",
    )
    dead = connect(load_config().db_dsn)
    dead.close()
    with pytest.raises(bv.BoardDbUnavailableError):
        bv.submit_slots(
            dead,
            bv.human_caller(),
            bv.SlotSubmitInput(
                task_id=task_id,
                answers=[
                    bv.SlotAnswerInput(
                        slot_type="Q", slot_id=qa["qa_id"], value="blue"
                    )
                ],
            ),
        )
    row = engine.fetchone(
        "SELECT answer, status FROM qa WHERE qa_id = %s", (qa["qa_id"],)
    )
    assert row == {"answer": None, "status": "OPEN"}
    with pytest.raises(bv.BoardDbUnavailableError):
        bv.park_task(dead, bv.human_caller(), bv.TaskIdInput(task_id=task_id))


@requires_db
def test_submit_slots_non_human_unknown_task_and_cancel_refusals(engine):
    task_id = PREFIX + "refuse"
    _task(engine, "refuse")
    worker = _worker(engine, task_id, 992107)
    qa = ask_qa(
        engine,
        task_id,
        "preference?",
        agent_id=worker,
        slot_ref="1",
        human_trigger="human-only-info",
    )
    agent = bv.declared_agent_caller(worker, task_id=task_id)
    with pytest.raises(bv.BoardAccessRefused):
        bv.submit_slots(
            engine,
            agent,
            bv.SlotSubmitInput(
                task_id=task_id,
                answers=[
                    bv.SlotAnswerInput(
                        slot_type="Q", slot_id=qa["qa_id"], value="blue"
                    )
                ],
            ),
        )
    assert engine.fetchone(
        "SELECT answer, status FROM qa WHERE qa_id = %s", (qa["qa_id"],)
    ) == {"answer": None, "status": "OPEN"}
    with pytest.raises(bv.BoardAccessRefused):
        bv.fill_gate(
            engine,
            agent,
            bv.GateFillInput(
                task_id=task_id, gate="charter-gate", verdict="proceed"
            ),
        )
    with pytest.raises(bv.BoardNotFoundError):
        bv.submit_slots(
            engine,
            bv.human_caller(),
            bv.SlotSubmitInput(task_id=PREFIX + "missing", answers=[]),
        )

    held = fill_decision(engine, task_id, "charter-gate", "proceed")
    cancelled = bv.cancel_task(
        engine, bv.human_caller(), bv.CancelTaskInput(task_id=task_id)
    )
    assert cancelled.status == "CANCEL"
    assert cancelled.previous_status == "PLANNED"
    refusals = [
        lambda: bv.park_task(
            engine, bv.human_caller(), bv.TaskIdInput(task_id=task_id)
        ),
        lambda: bv.resume_task(
            engine, bv.human_caller(), bv.TaskIdInput(task_id=task_id)
        ),
        lambda: bv.fill_gate(
            engine,
            bv.human_caller(),
            bv.GateFillInput(
                task_id=task_id, gate="charter-gate", verdict="proceed"
            ),
        ),
        lambda: bv.release_gate(
            engine,
            bv.human_caller(),
            bv.GateReleaseInput(decision_id=held["decision_id"]),
        ),
        lambda: bv.submit_slots(
            engine,
            bv.human_caller(),
            bv.SlotSubmitInput(task_id=task_id, answers=[]),
        ),
        lambda: bv.spawn_worker(
            engine,
            bv.human_caller(),
            bv.SpawnWorkerInput(task_id=task_id, phase="intake"),
        ),
    ]
    for call in refusals:
        with pytest.raises(bv.BoardCommandRefused):
            call()
    with pytest.raises(bv.BoardNotFoundError):
        bv.cancel_task(
            engine,
            bv.human_caller(),
            bv.CancelTaskInput(task_id=PREFIX + "missing"),
        )


@requires_db
def test_fill_gate_and_release_gate_commands(engine):
    task_id = PREFIX + "gate"
    _task(engine, "gate")
    filled = bv.fill_gate(
        engine,
        bv.human_caller(),
        bv.GateFillInput(
            task_id=task_id, gate="charter-gate", verdict="proceed"
        ),
    )
    assert filled.status == "RELEASED" and filled.decided_by == "human"
    row = engine.fetchone(
        "SELECT verdict, status, decided_by FROM decisions "
        "WHERE decision_id = %s",
        (filled.decision_id,),
    )
    assert row == {
        "verdict": "proceed",
        "status": "RELEASED",
        "decided_by": "human",
    }
    inbox = engine.fetchall(
        "SELECT message_type, status FROM inbox WHERE task_id = %s",
        (task_id,),
    )
    assert any(
        item["message_type"] == "gate_decision"
        and item["status"] == "RELEASED"
        for item in inbox
    )
    with pytest.raises(bv.BoardCommandRefused):
        bv.fill_gate(
            engine,
            bv.human_caller(),
            bv.GateFillInput(
                task_id=task_id, gate="not-a-gate", verdict="X"
            ),
        )
    held = fill_decision(engine, task_id, "plan-approval", "APPROVE")
    released = bv.release_gate(
        engine,
        bv.human_caller(),
        bv.GateReleaseInput(decision_id=held["decision_id"]),
    )
    assert released.status == "RELEASED"
    assert released.decision_id == held["decision_id"]
    assert released.task_id == task_id
    assert engine.fetchone(
        "SELECT status FROM decisions WHERE decision_id = %s",
        (held["decision_id"],),
    )["status"] == "RELEASED"
    missing_id = engine.fetchone(
        "SELECT COALESCE(MAX(decision_id), 0) + 100000 AS n FROM decisions"
    )["n"]
    with pytest.raises(bv.BoardNotFoundError):
        bv.release_gate(
            engine,
            bv.human_caller(),
            bv.GateReleaseInput(decision_id=int(missing_id)),
        )


@requires_db
def test_park_resume_and_spawn_commands(engine):
    task_id = PREFIX + "park"
    _task(engine, "park")
    parked = bv.park_task(
        engine, bv.human_caller(), bv.TaskIdInput(task_id=task_id)
    )
    assert parked.status == "ON_STALE" and parked.previous_status == "PLANNED"
    resumed = bv.resume_task(
        engine, bv.human_caller(), bv.TaskIdInput(task_id=task_id)
    )
    assert resumed.status == "PLANNED" and resumed.previous_status == "ON_STALE"
    audits = [
        row["action"]
        for row in engine.fetchall(
            "SELECT action FROM audit_trail WHERE entity = 'task' "
            "AND entity_id = %s",
            (task_id,),
        )
    ]
    assert "park:on_stale:manual" in audits
    assert any(action.startswith("resume:") for action in audits)

    spawned = bv.spawn_worker(
        engine,
        bv.human_caller(node_id=NODE),
        bv.SpawnWorkerInput(task_id=task_id, phase="intake", node_id=NODE),
    )
    assert spawned.spawned is True and spawned.role == "worker"
    assert spawned.notice_id is not None and spawned.phase == "intake"
    assert spawned.area_id == bv.implicit_area(PROJECT)
    notice = engine.fetchone(
        "SELECT notice_type, recipient_role FROM notices WHERE notice_id = %s",
        (spawned.notice_id,),
    )
    assert notice == {"notice_type": "spawn", "recipient_role": "worker"}
    with pytest.raises(bv.BoardCommandRefused):
        bv.spawn_worker(
            engine,
            bv.human_caller(),
            bv.SpawnWorkerInput(
                task_id=task_id, phase="intake", role="reviewer"
            ),
        )

    bv.pause_node(
        engine,
        bv.human_caller(node_id=NODE),
        bv.NodePauseInput(paused=True, node_id=NODE),
    )
    with pytest.raises(bv.BoardCommandRefused) as excinfo:
        bv.spawn_worker(
            engine,
            bv.human_caller(node_id=NODE),
            bv.SpawnWorkerInput(task_id=task_id, phase="intake", node_id=NODE),
        )
    assert "paused" in str(excinfo.value)
    bv.resume_node(
        engine,
        bv.human_caller(node_id=NODE),
        bv.NodePauseInput(paused=False, node_id=NODE),
    )


@requires_db
def test_node_pause_commands(engine):
    paused = bv.pause_node(engine, bv.human_caller(node_id=NODE))
    assert paused.paused is True and paused.node_id == NODE
    assert paused.paused_by == "human"
    assert is_node_paused(engine, NODE) is True
    view = bv.build_node_pause(engine, bv.human_caller(node_id=NODE), NODE)
    assert view.paused is True
    resumed = bv.resume_node(engine, bv.human_caller(node_id=NODE))
    assert resumed.paused is False and resumed.paused_at is None
    assert is_node_paused(engine, NODE) is False
    with pytest.raises(bv.BoardCommandRefused):
        bv.set_node_pause(
            engine,
            bv.human_caller(),
            bv.NodePauseInput(paused=True, node_id=None),
        )


@requires_db
def test_deregister_agent_command(engine):
    task_id = PREFIX + "dereg"
    _task(engine, "dereg")
    worker = _worker(engine, task_id, 992111)
    engine.execute(
        "INSERT INTO claims (task_id, worker_id, phase, resource_tokens, "
        "status, reason, created_at, created_by) VALUES "
        "(%s, %s, 'intake', '[]', 'DECLARED', 'x', %s, 'human')",
        (task_id, worker, now_epoch()),
    )
    result = bv.deregister_agent(
        engine, bv.human_caller(), bv.DeregisterAgentInput(agent_id=worker)
    )
    assert result.deregistered is True
    assert result.agent_id == worker and result.role == "worker"
    assert engine.fetchone(
        "SELECT 1 AS ok FROM agents WHERE agent_id = %s", (worker,)
    ) is None
    claim = engine.fetchone(
        "SELECT status FROM claims WHERE task_id = %s AND worker_id = %s",
        (task_id, worker),
    )
    assert claim["status"] == "RELEASED"
    with pytest.raises(bv.BoardNotFoundError):
        bv.deregister_agent(
            engine,
            bv.human_caller(),
            bv.DeregisterAgentInput(agent_id=PREFIX + "no-agent"),
        )


@requires_db
def test_pending_add_and_decide_commands(engine):
    added = bv.add_pending(
        engine,
        bv.human_caller(),
        bv.PendingAddInput(body=PREFIX + "idea", project_id=PROJECT),
    )
    assert added.pending_id is not None
    assert added.pending is not None and added.pending.state == "PENDING"
    assert added.pending.source == "board" and added.pending.author == "human"
    row = engine.fetchone(
        "SELECT state, project_id, source, author FROM pending_items "
        "WHERE pending_id = %s",
        (added.pending_id,),
    )
    assert row == {
        "state": "PENDING",
        "project_id": PROJECT,
        "source": "board",
        "author": "human",
    }
    dismissed = bv.decide_pending(
        engine,
        bv.human_caller(),
        bv.PendingDecideInput(
            pending_id=added.pending_id, decision="dismiss"
        ),
    )
    assert dismissed.state == "DISMISSED"
    assert dismissed.pending_id == added.pending_id
    with pytest.raises(bv.BoardCommandRefused):
        bv.decide_pending(
            engine,
            bv.human_caller(),
            bv.PendingDecideInput(
                pending_id=added.pending_id, decision="bogus"
            ),
        )
    with pytest.raises(bv.BoardCommandRefused):
        bv.add_pending(
            engine, bv.human_caller(), bv.PendingAddInput(body="   ")
        )


@requires_db
def test_helper_bind_refusals_and_unbind_command(engine):
    with pytest.raises(bv.BoardCommandRefused):
        bv.bind_helper(
            engine,
            bv.human_caller(node_id=NODE),
            bv.HelperBindInput(
                pid=999993, harness="codex", project_id=PROJECT, node_id=NODE
            ),
        )
    with pytest.raises(bv.BoardCommandRefused):
        bv.bind_helper(
            engine,
            bv.human_caller(node_id=NODE),
            bv.HelperBindInput(
                pid=999993, harness="nope", project_id=PROJECT, node_id=NODE
            ),
        )
    engine.execute(
        "INSERT INTO agents (agent_id, pid, harness, role, project_id, "
        "node_id, bound_by, created_at) VALUES "
        "('test-bcmd-helper', 999994, 'codex', 'helper', %s, %s, 'human', %s)",
        (PROJECT, NODE, now_epoch()),
    )
    result = bv.unbind_helper(
        engine,
        bv.human_caller(),
        bv.HelperUnbindInput(pid=999994, harness="codex"),
    )
    assert result.pid == 999994 and result.count == 1
    assert result.unbound == ["test-bcmd-helper"]
    assert engine.fetchone(
        "SELECT 1 AS ok FROM agents WHERE agent_id = 'test-bcmd-helper'"
    ) is None
    again = bv.unbind_helper(
        engine,
        bv.human_caller(),
        bv.HelperUnbindInput(pid=999994, harness="codex"),
    )
    assert again.count == 0 and again.unbound == []


@requires_db
def test_legacy_submit_slots_parity(engine):
    task_id = PREFIX + "legacy"
    _task(engine, "legacy")
    worker = _worker(engine, task_id, 992121)
    qa = ask_qa(
        engine,
        task_id,
        "preference?",
        agent_id=worker,
        slot_ref="1",
        human_trigger="human-only-info",
    )
    result = board_mod._submit_slots(
        engine, task_id, {f"qa_{qa['qa_id']}": "green"}
    )
    assert isinstance(result, bv.SlotSubmitResult)
    assert len(result.applied) == 1
    assert result.applied[0]["value"] == "green"
    row = engine.fetchone(
        "SELECT answer, status, filled_by FROM qa WHERE qa_id = %s",
        (qa["qa_id"],),
    )
    assert row == {
        "answer": "green",
        "status": "ANSWERED",
        "filled_by": "human",
    }
    ledger = engine.fetchone(
        "SELECT slot_type, resolution, filled_by FROM slot_resolutions "
        "WHERE task_id = %s AND slot_type = 'Q'",
        (task_id,),
    )
    assert ledger == {
        "slot_type": "Q",
        "resolution": "green",
        "filled_by": "human",
    }
