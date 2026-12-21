"""Board fix tests (v7.0.5, 2026-12-18): artifact slot states,
pinned modal header/footer, human slots in phase modal (option B,
migration 0025), text-overflow popover truncation.
"""

from __future__ import annotations

import pytest

from workflow_app.board import (
    ART_CONSUMED,
    ART_FILLED,
    ART_FRESH,
    ART_TO_FILL,
    _artifact_slot_state,
    _page,
    _phase_cards,
    _slot_fields,
    _task_detail_html,
    _trunc,
)
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.human import fill_decision
from workflow_app.plane import create_task
from workflow_app.roles import declare_role
from workflow_app.worker import ask_qa

PROJECT = "test-board-project"
NODE = "test-board-node"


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


def test_artifact_slot_states_per_phase():
    artifacts = [
        {"artifact_id": 1, "name": "plan.md", "phase": "plan",
         "created_at": 1, "updated_at": 1},
        {"artifact_id": 2, "name": "review.md", "phase": "impl",
         "created_at": 2, "updated_at": 2},
    ]
    # current phase = impl (index 1)
    assert _artifact_slot_state(0, 1, "plan", "plan.md", artifacts)[0] == ART_CONSUMED
    assert _artifact_slot_state(1, 1, "impl", "review.md", artifacts)[0] == ART_FRESH
    # carried: plan.md required again in plan-review, submitted under plan
    state, row = _artifact_slot_state(2, 1, "plan-review", "plan.md", artifacts)
    assert state == ART_FILLED and row["phase"] == "plan"
    assert _artifact_slot_state(1, 1, "impl", "missing.md", artifacts)[0] == ART_TO_FILL


def test_trunc_only_when_long():
    assert "trunc" not in _trunc("short")
    long = _trunc("x" * 200)
    assert 'class="trunc"' in long and "data-full=" in long


def test_page_has_popover_and_pinned_modal_css():
    page = _page("Dashboard", "<p>hi</p>", "dashboard").decode()
    assert 'id="text-popover"' in page
    assert ".modal-head" in page and ".modal-foot" in page
    assert "max-height: 85vh" in page
    assert "art-tofill" in page


@pytest.fixture()
def engine():
    eng = connect(load_config().db_dsn)
    eng.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING", (PROJECT, PROJECT))
    eng.execute(
        "INSERT INTO nodes (node_id, created_at) VALUES (%s, %s) "
        "ON CONFLICT (node_id) DO NOTHING", (NODE, now_epoch()))
    yield eng
    for table in ("qa", "inbox", "notices", "worklog", "decisions",
                  "claims", "artifacts", "reviews", "slot_attempts",
                  "slot_resolutions"):
        try:
            eng.execute(f"DELETE FROM {table} WHERE task_id LIKE 'test-board-%'")
        except Exception:
            pass
    eng.execute("DELETE FROM agents WHERE node_id = %s", (NODE,))
    eng.execute("DELETE FROM tasks WHERE task_id LIKE 'test-board-%'")
    eng.close()


@requires_db
def test_slot_phase_stamped_and_in_phase_modal(engine):
    plane = declare_role(engine, "plane", pid=880101, harness="claude",
                         node_id=NODE, project_id=PROJECT)["agent_id"]
    worker = declare_role(engine, "worker", pid=880102, harness="claude",
                          node_id=NODE, project_id=PROJECT)["agent_id"]
    task = create_task(engine, "feature", "board slots", PROJECT,
                       task_id="test-board-slots", agent_id=plane)
    phase = task["phase"]
    qa = ask_qa(engine, "test-board-slots", "which colour?",
                agent_id=worker, human_trigger="human-only-info")
    assert qa["phase"] == phase
    # Dn: gate of current phase if any, else skip decision stamp check
    form = engine.fetchone(
        "SELECT phases FROM forms WHERE form_id='feature' AND form_version=%s",
        (task["form_version"],))
    from workflow_app.db import parse_json_fields
    entries = parse_json_fields(form, "phases").get("phases") or []
    gate = next((e.get("gate") for e in entries if e.get("phase") == phase), None)
    if gate:
        gates = parse_json_fields(
            engine.fetchone(
                "SELECT gates FROM forms WHERE form_id='feature' "
                "AND form_version=%s", (task["form_version"],)), "gates")
        verdicts = next((g.get("verdicts") for g in gates.get("gates") or []
                         if g.get("gate") == gate), None)
        if verdicts:
            decision = fill_decision(engine, "test-board-slots", gate,
                                     verdicts[0], agent_id=plane)
            assert decision["phase"] == phase
    fields = _slot_fields(engine, {"task_id": "test-board-slots",
                                   "status": task["status"]})
    assert fields and fields[0][0] == phase
    cards = _phase_cards(engine, task)
    assert "Human slots" in cards
    assert "which colour?" in cards
    assert 'class="modal-head"' in cards and 'class="modal-foot"' in cards
    assert "TO FILL" in cards  # current phase required artifacts missing
    status, detail = _task_detail_html(engine, "test-board-slots", NODE)
    assert status == 200
    assert "TO FILL" in detail
    assert 'id="artifact-modal"' in detail
    assert detail.index("TO FILL") < detail.index("Worklog")


class _FakeEngine:
    def __init__(self, ref, repo=None):
        self.ref, self.repo = ref, repo
    def fetchone(self, sql, params=()):
        if "FROM artifacts" in sql:
            return {"name": "plan.md", "phase": "plan", "kind": "document",
                    "content_ref": self.ref, "project_id": PROJECT}
        if "project_locations" in sql:
            return {"repo": self.repo} if self.repo else None
        return None


def test_inline_document_ref_renders_as_markdown():
    from workflow_app.board import _artifact_content_html
    doc = "# PLAN — task (rev 1)\n\n" + ("body line\n" * 400)
    status, body = _artifact_content_html(_FakeEngine(doc), "t", 1, NODE)
    assert status == 200 and "PLAN" in body and "inline document" in body


def test_inline_document_ref_oversized_falls_back():
    from workflow_app.board import _artifact_content_html
    doc = "# big\n" + ("x" * 200_001)
    status, body = _artifact_content_html(_FakeEngine(doc), "t", 1, NODE)
    assert status == 200 and "over the 200 KB render cap" in body


def test_long_single_line_ref_no_newline_cannot_raise(tmp_path):
    from workflow_app.board import _artifact_content_html
    ref = "y" * 6000
    status, body = _artifact_content_html(
        _FakeEngine(ref, repo=str(tmp_path)), "t", 1, NODE)
    assert status == 200 and "not a readable file" in body
