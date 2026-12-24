"""Form v2: actor/step schema, FAIL edges, review-subagent anchor,
WAITING_FOR_REVIEW, pending area, dead-agent clear, migration remap."""
import json
from pathlib import Path
import pytest
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.forms import validate_form, render_step_instruction
from workflow_app.plane import create_task, transition, request_review
from workflow_app.worker import record_review, submit_artifact, claim
from workflow_app.human import fill_decision
from workflow_app.pending import add_pending, list_pending, decide_pending
from workflow_app.stale import clear_dead_agents

APP=Path(__file__).resolve().parents[1]; PROJECT="test-v2-project"; PREFIX="test-v2-"
def _db():
    try:
        e=connect(load_config().db_dsn); ok=e.health().get("ok"); e.close(); return bool(ok)
    except Exception: return False
requires_db=pytest.mark.skipif(not _db(),reason="no local Postgres")
@pytest.fixture()
def engine():
    e=connect(load_config().db_dsn)
    e.execute("INSERT INTO projects (project_id,name) VALUES (%s,%s) ON CONFLICT DO NOTHING",(PROJECT,PROJECT))
    yield e
    for t in ("notices","inbox","claims","artifacts","reviews","decisions","qa"):
        e.execute(f"DELETE FROM {t} WHERE task_id LIKE '{PREFIX}%'")
    e.execute("DELETE FROM pending_items WHERE body LIKE 'v2test%'")
    e.execute("DELETE FROM agents WHERE agent_id LIKE 'v2test%'")
    e.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'"); e.close()

def test_v2_form_schema_and_render():
    forms=json.loads((APP/"seeds/forms.json").read_text())["forms"]
    v2=[f for f in forms if f["form_id"]=="feature" and f["form_version"]==2][0]
    v3=[f for f in forms if f["form_id"]=="feature" and f["form_version"]==3][0]
    validate_form(v2)
    validate_form(v3)
    assert [p["actor"] for p in v2["phases"] if p["phase"]=="code-review"]==["review-subagent"]
    assert len({p["step_id"] for p in v2["phases"]})==len(v2["phases"])
    # v2 stays immutable; the plan-review ordering fix is published as v3.
    v2_phase_gates={p["phase"]:p["gate"] for p in v2["phases"]}
    assert v2_phase_gates["plan"]=="plan-approval"
    assert v2_phase_gates["plan-review"]=="plan-approval"
    assert "plan-review" not in [g["gate"] for g in v2["gates"]]
    v3_phase_gates={p["phase"]:p["gate"] for p in v3["phases"]}
    assert v3_phase_gates["plan"]=="plan-review"
    assert v3_phase_gates["plan-review"]=="plan-review"
    assert v3_phase_gates["human-approval"]=="plan-approval"
    plan_review_gate=next(g for g in v3["gates"] if g["gate"]=="plan-review")
    assert plan_review_gate["type"]=="plane check"
    assert plan_review_gate["verdicts"]==["PASS","FAIL"]
    assert all(p["step_id"].startswith("feature-v3-") for p in v3["phases"])
    out=render_step_instruction(v3["phases"][6],{"base_commit":"aaa","head_commit":"bbb"})
    assert "aaa" in out and "skill:review" in out

@requires_db
def test_fail_edge_evidence_and_anchor_and_waiting(engine):
    tid=PREFIX+"a"; create_task(engine,"feature","v2test task",PROJECT,task_id=tid)
    task=engine.fetchone("SELECT form_version,phase FROM tasks WHERE task_id=%s",(tid,))
    assert task["form_version"]==3 and task["phase"]=="intake"
    engine.execute("UPDATE tasks SET phase='final-review',status='WAITING_FOR_REVIEW' WHERE task_id=%s",(tid,))
    with pytest.raises(ValueError,match="evidence"):
        transition(engine,tid,phase="fix")
    moved=transition(engine,tid,phase="fix",evidence="FAIL finding F1 drift")
    assert moved["phase"]=="fix"
    # fix -> code-review loop
    moved=transition(engine,tid,phase="code-review",evidence="fix commits landed")
    assert moved["phase"]=="code-review"
    with pytest.raises(ValueError,match="anchor"):
        request_review(engine,tid,"code-review")
    slot=request_review(engine,tid,"code-review",base_commit="aaa",head_commit="bbb",step_id="feature-v3-07-code-review")
    with pytest.raises(ValueError,match="run_id"):
        record_review(engine,slot["review_id"],"FAIL",[{"text":"x"}])
    rec=record_review(engine,slot["review_id"],"FAIL",[{"text":"x"}],run_id="run1")
    assert rec["findings"][0]["author"]=="review-subagent:run1"
    with pytest.raises(ValueError,match="backward|legal"):
        transition(engine,tid,phase="intake",evidence="no")

@requires_db
def test_plan_review_precedes_human_plan_approval(engine):
    tid=PREFIX+"plan-review-order"
    created=create_task(engine,"feature","v2test review order",PROJECT,task_id=tid)
    assert created["form_version"]==3
    engine.execute("UPDATE tasks SET phase='plan',status='WAITING_FOR_REVIEW' WHERE task_id=%s",(tid,))
    slot=request_review(engine,tid,"plan-review",base_commit="aaa",head_commit="bbb",step_id="feature-v3-04-plan-review")
    record_review(engine,slot["review_id"],"PASS",[],run_id="plan-review-run")
    moved=transition(engine,tid,phase="plan-review")
    assert moved["phase"]=="plan-review"
    moved=transition(engine,tid,phase="human-approval")
    assert moved["phase"]=="human-approval"
    with pytest.raises(ValueError,match="plan-approval"):
        transition(engine,tid,phase="impl")
    fill_decision(engine,tid,"plan-approval","APPROVE",release=True)
    moved=transition(engine,tid,phase="impl")
    assert moved["phase"]=="impl"

@requires_db
def test_pending_and_dead_agent(engine):
    item=add_pending(engine,"v2test idea",source="idea",author="human",project_id=PROJECT,actor="human")
    assert list_pending(engine,project_id=PROJECT)
    held=decide_pending(engine,item["pending_id"],"hold",actor="human"); assert held["state"]=="HELD"
    promoted=decide_pending(engine,item["pending_id"],"promote",actor="human")
    assert promoted["state"]=="PROMOTED" and promoted["task"]["phase"]=="intake"
    assert "Promoted from pending" in promoted["task"]["goal"]
    engine.execute(f"DELETE FROM tasks WHERE task_id=%s",(promoted["promoted_task_id"],))
    old=now_epoch()-7200
    for aid,role in (("v2test-dead","worker"),("v2test-helper","helper")):
        engine.execute("INSERT INTO agents (agent_id,role,last_heartbeat) VALUES (%s,%s,%s) ON CONFLICT (agent_id) DO UPDATE SET role=%s,last_heartbeat=%s",(aid,role,old,role,old))
    cleared=clear_dead_agents(engine)
    assert "v2test-dead" in cleared and "v2test-helper" not in cleared
    assert clear_dead_agents(engine)==[] or "v2test-dead" not in clear_dead_agents(engine)

def test_claude_adapter_flags_and_version():
    from workflow_app import __version__
    from workflow_app.adapters import ClaudeAdapter
    assert __version__ == "7.0.6"
    cmd = ClaudeAdapter()._command("prompt", "/tmp")
    assert cmd == ["claude","--print","--verbose","--output-format","stream-json","--allowedTools","mcp__workflow","--","prompt"]

@requires_db
def test_cancel_human_order_overrides(engine):
    tid=PREFIX+"cancel"; create_task(engine,"bugfix","v2test cancel",PROJECT,task_id=tid)
    assert engine.fetchone("SELECT form_version FROM tasks WHERE task_id=%s",(tid,))["form_version"]==2
    engine.execute("UPDATE tasks SET status='ON_STALE',phase='code-review' WHERE task_id=%s",(tid,))
    engine.execute("INSERT INTO claims (task_id,worker_id,phase,status,created_at) VALUES (%s,'w1','code-review','EXECUTING',%s)",(tid,now_epoch()))
    with pytest.raises(ValueError,match="human-order only"):
        transition(engine,tid,to_status="CANCEL",evidence="agent idea")
    moved=transition(engine,tid,to_status="CANCEL",evidence="human: cancel it",human_order=True)
    assert moved["status"]=="CANCEL"
    assert engine.fetchone("SELECT status FROM claims WHERE task_id=%s",(tid,))["status"]=="RELEASED"
