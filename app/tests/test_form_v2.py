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
    for t in ("notices","inbox","worklog","claims","artifacts","reviews","decisions","qa"):
        e.execute(f"DELETE FROM {t} WHERE task_id LIKE '{PREFIX}%'")
    e.execute("DELETE FROM pending_items WHERE body LIKE 'v2test%'")
    e.execute("DELETE FROM agents WHERE agent_id LIKE 'v2test%'")
    e.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'"); e.close()

def test_v2_form_schema_and_render():
    forms=json.loads((APP/"seeds/forms.json").read_text())["forms"]
    v2=[f for f in forms if f["form_id"]=="feature" and f["form_version"]==2][0]
    v3=[f for f in forms if f["form_id"]=="feature" and f["form_version"]==3][0]
    v4=[f for f in forms if f["form_id"]=="feature" and f["form_version"]==4][0]
    validate_form(v2)
    validate_form(v3)
    validate_form(v4)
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
    # v3 stays immutable: the intake/charter ownership fix is published as v4.
    v3_actors={p["phase"]:p["actor"] for p in v3["phases"]}
    assert v3_actors["intake"]=="worker" and v3_actors["charter"]=="worker"
    v4_actors={p["phase"]:p["actor"] for p in v4["phases"]}
    assert v4_actors["intake"]=="plane" and v4_actors["charter"]=="plane"
    assert all(p["step_id"].startswith("feature-v4-") for p in v4["phases"])
    out=render_step_instruction(v3["phases"][6],{"base_commit":"aaa","head_commit":"bbb"})
    assert "aaa" in out and "skill:review" in out

@requires_db
def test_fail_edge_evidence_and_anchor_and_waiting(engine):
    tid=PREFIX+"a"; create_task(engine,"feature","v2test task",PROJECT,task_id=tid)
    task=engine.fetchone("SELECT form_version,phase FROM tasks WHERE task_id=%s",(tid,))
    assert task["form_version"]==5 and task["phase"]=="intake"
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
    slot=request_review(engine,tid,"code-review",base_commit="aaa",head_commit="bbb",step_id="feature-v4-07-code-review")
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
    assert created["form_version"]==5
    engine.execute("UPDATE tasks SET phase='plan',status='WAITING_FOR_REVIEW' WHERE task_id=%s",(tid,))
    slot=request_review(engine,tid,"plan-review",base_commit="aaa",head_commit="bbb",step_id="feature-v4-04-plan-review")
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
    assert engine.fetchone("SELECT form_version FROM tasks WHERE task_id=%s",(tid,))["form_version"]==4
    engine.execute("UPDATE tasks SET status='ON_STALE',phase='code-review' WHERE task_id=%s",(tid,))
    engine.execute("INSERT INTO claims (task_id,worker_id,phase,status,created_at) VALUES (%s,'w1','code-review','EXECUTING',%s)",(tid,now_epoch()))
    with pytest.raises(ValueError,match="human-order only"):
        transition(engine,tid,to_status="CANCEL",evidence="agent idea")
    moved=transition(engine,tid,to_status="CANCEL",evidence="human: cancel it",human_order=True)
    assert moved["status"]=="CANCEL"
    assert engine.fetchone("SELECT status FROM claims WHERE task_id=%s",(tid,))["status"]=="RELEASED"


@requires_db
def test_adjudication_returns_work_phase_status(engine):
    """A verdict (record_review) and a gate release both end the wait:
    the task returns to the status its phase declares (fix ->
    IN_PROGRESS). A review phase declaring WAITING_FOR_REVIEW itself is
    a no-op — the leaving transition is the move."""
    tid=PREFIX+"adj"; create_task(engine,"feature","v2test adjudication",PROJECT,task_id=tid)
    engine.execute("UPDATE tasks SET phase='fix',status='WAITING_FOR_REVIEW' WHERE task_id=%s",(tid,))
    slot=request_review(engine,tid,"code-review",base_commit="aaa",head_commit="bbb",step_id="feature-v4-07-code-review")
    rec=record_review(engine,slot["review_id"],"PASS",[],run_id="adj-run")
    assert rec["verdict"]=="PASS"
    task=engine.fetchone("SELECT phase,status FROM tasks WHERE task_id=%s",(tid,))
    # fix declares IN_PROGRESS: verdict landed -> waiting is over
    assert task["status"]=="IN_PROGRESS" and task["phase"]=="fix"
    # FIX verdict: same return (routing is the plane's follow-up move)
    engine.execute("UPDATE tasks SET status='WAITING_FOR_REVIEW' WHERE task_id=%s",(tid,))
    slot2=request_review(engine,tid,"code-review",base_commit="aaa",head_commit="ccc",step_id="feature-v4-07-code-review")
    record_review(engine,slot2["review_id"],"FAIL",[{"text":"x","severity":"major"}],run_id="adj-run2")
    assert engine.fetchone("SELECT status FROM tasks WHERE task_id=%s",(tid,))["status"]=="IN_PROGRESS"
    # Gate-release leg: fix-routing released -> back to IN_PROGRESS
    engine.execute("UPDATE tasks SET status='WAITING_FOR_REVIEW' WHERE task_id=%s",(tid,))
    decision=fill_decision(engine,tid,"fix-routing","routed",release=True)
    assert decision["status"]=="RELEASED"
    assert engine.fetchone("SELECT status FROM tasks WHERE task_id=%s",(tid,))["status"]=="IN_PROGRESS"
    # Review phase itself declares WAITING_FOR_REVIEW: release is a no-op
    engine.execute("UPDATE tasks SET phase='final-review',status='WAITING_FOR_REVIEW' WHERE task_id=%s",(tid,))
    fill_decision(engine,tid,"human-review","PASS",release=True)
    assert engine.fetchone("SELECT status FROM tasks WHERE task_id=%s",(tid,))["status"]=="WAITING_FOR_REVIEW"
    # Adjudication leg is audited
    audit=engine.fetchone("SELECT action FROM audit_trail WHERE entity='task' AND entity_id=%s AND action LIKE 'status:adjudicated:%%' ORDER BY audit_id DESC",(tid,))
    assert audit and "WAITING_FOR_REVIEW->IN_PROGRESS" in audit["action"]


@requires_db
def test_phase_close_notice_signals_plane(engine):
    """A phase-closing submit_artifact on a work phase (fix/impl/...)
    proactively notices the plane — phase-close is no longer silent."""
    tid=PREFIX+"notice"; create_task(engine,"feature","v2test close notice",PROJECT,task_id=tid)
    engine.execute("UPDATE tasks SET phase='fix',status='IN_PROGRESS' WHERE task_id=%s",(tid,))
    engine.execute("INSERT INTO claims (task_id,worker_id,phase,status,created_at) VALUES (%s,'v2test-worker','fix','EXECUTING',%s)",(tid,now_epoch()))
    engine.execute("INSERT INTO agents (agent_id,role,last_heartbeat) VALUES ('v2test-worker','worker',%s) ON CONFLICT (agent_id) DO UPDATE SET role='worker',last_heartbeat=%s",(now_epoch(),now_epoch()))
    submit_artifact(engine,tid,"fix-commits",content_ref=json.dumps(["c46abde1a"]),phase="fix",agent_id="v2test-worker")
    row=engine.fetchone("SELECT status FROM tasks WHERE task_id=%s",(tid,))
    assert row["status"]=="WAITING_FOR_REVIEW"
    notice=engine.fetchone(
        """SELECT body FROM notices WHERE task_id=%s
           AND notice_type='artifact_submitted_awaiting_review'
           AND recipient_role='plane'""",(tid,))
    assert notice is not None, "plane notice must fire on phase close"
    import json as _json
    body=_json.loads(notice["body"])
    assert body["phase"]=="fix" and body["status"]=="WAITING_FOR_REVIEW"
    # Second submit of the same phase does NOT re-notify (status guard)
    before=engine.fetchone("SELECT count(*) AS n FROM notices WHERE task_id=%s AND notice_type='artifact_submitted_awaiting_review'",(tid,))["n"]
    submit_artifact(engine,tid,"fix-commits",content_ref=json.dumps(["c46abde1a"]),phase="fix",agent_id="v2test-worker")
    after=engine.fetchone("SELECT count(*) AS n FROM notices WHERE task_id=%s AND notice_type='artifact_submitted_awaiting_review'",(tid,))["n"]
    assert after==before, "no duplicate notice while already WAITING_FOR_REVIEW"


@requires_db
def test_campaign_go_decision_never_satisfies_close_row(engine):
    """RC3: a human CAMPAIGN decision authorizes RUNNING the campaign —
    it never satisfies a phase-close artifact row. Only a WAIVE, or a
    test-result-review PASS recorded on the closing phase itself, closes."""
    from workflow_app.plane import _required_artifacts_for_phase, _recorded_form
    tid=PREFIX+"rc3"; create_task(engine,"feature","v2test rc3 close semantics",PROJECT,task_id=tid)
    engine.execute("UPDATE tasks SET phase='smoke-test',status='IN_PROGRESS' WHERE task_id=%s",(tid,))
    engine.execute("INSERT INTO claims (task_id,worker_id,phase,status,created_at) VALUES (%s,'v2test-worker','smoke-test','EXECUTING',%s)",(tid,now_epoch()))
    engine.execute("INSERT INTO agents (agent_id,role,last_heartbeat) VALUES ('v2test-worker','worker',%s) ON CONFLICT (agent_id) DO UPDATE SET role='worker',last_heartbeat=%s",(now_epoch(),now_epoch()))
    submit_artifact(engine,tid,"manual-test-charter.md",content_ref="# charter\ninstruction-count: 1\n",phase="smoke-test",agent_id="v2test-worker")
    fill_decision(engine,tid,"smoke-test-question","CAMPAIGN",release=True)
    task=engine.fetchone("SELECT * FROM tasks WHERE task_id=%s",(tid,))
    form=_recorded_form(engine,task)
    res=_required_artifacts_for_phase(engine,tid,form,"smoke-test")
    assert res["ok"] is False, "CAMPAIGN decision must not satisfy the close set"
    assert "manual-test-evidence.md" in res["missing"], "evidence doc is required under CAMPAIGN"
    assert "manual-testing.md" in res["missing"], "row artifact unsatisfied: no PASS/WAIVE on this phase"
    # evidence doc submitted -> row still missing
    submit_artifact(engine,tid,"manual-test-evidence.md",content_ref="# evidence\nreq/resp verbatim\n",phase="smoke-test",agent_id="v2test-worker")
    res=_required_artifacts_for_phase(engine,tid,form,"smoke-test")
    assert res["ok"] is False and res["missing"]==["manual-testing.md"]
    # evidence present -> the PASS fill is accepted, and it closes
    fill_decision(engine,tid,"test-result-review","PASS",release=True)
    res=_required_artifacts_for_phase(engine,tid,form,"smoke-test")
    assert res["ok"] is True, "evidence + PASS on the closing phase closes"
    # WAIVE path: question gate WAIVE (fresh task) satisfies close without evidence
    tid2=PREFIX+"rc3w"; create_task(engine,"feature","v2test rc3 waive",PROJECT,task_id=tid2)
    engine.execute("UPDATE tasks SET phase='smoke-test',status='IN_PROGRESS' WHERE task_id=%s",(tid2,))
    fill_decision(engine,tid2,"smoke-test-question","WAIVE",release=True)
    task2=engine.fetchone("SELECT * FROM tasks WHERE task_id=%s",(tid2,))
    res2=_required_artifacts_for_phase(engine,tid2,_recorded_form(engine,task2),"smoke-test")
    assert res2["ok"] is True, "WAIVE closes without evidence products"


@requires_db
def test_stale_close_rows_are_temporally_quarantined(engine):
    """Temporal scoping: a PASS recorded BEFORE the current phase entry
    does not satisfy the close row (a stale verdict from before a rewind)."""
    from workflow_app.plane import _required_artifacts_for_phase, _recorded_form
    from workflow_app.audit import record_audit
    tid=PREFIX+"rc3t"; create_task(engine,"feature","v2test rc3 temporal",PROJECT,task_id=tid)
    engine.execute("UPDATE tasks SET phase='smoke-test',status='IN_PROGRESS' WHERE task_id=%s",(tid,))
    engine.execute("INSERT INTO claims (task_id,worker_id,phase,status,created_at) VALUES (%s,'v2test-worker','smoke-test','EXECUTING',%s)",(tid,now_epoch()-100))
    engine.execute("INSERT INTO agents (agent_id,role,last_heartbeat) VALUES ('v2test-worker','worker',%s) ON CONFLICT (agent_id) DO UPDATE SET role='worker',last_heartbeat=%s",(now_epoch(),now_epoch()))
    submit_artifact(engine,tid,"manual-test-charter.md",content_ref="# c\n",phase="smoke-test",agent_id="v2test-worker")
    submit_artifact(engine,tid,"manual-test-evidence.md",content_ref="# e\n",phase="smoke-test",agent_id="v2test-worker")
    fill_decision(engine,tid,"smoke-test-question","CAMPAIGN",release=True)
    # PASS recorded, then back-dated BEFORE the phase entry below
    fill_decision(engine,tid,"test-result-review","PASS",release=True)
    engine.execute("UPDATE decisions SET created_at=%s WHERE task_id=%s AND gate='test-result-review'",(now_epoch()-50,tid))
    with engine.transaction():
        record_audit(engine,"task",tid,"transition:code-review->smoke-test","test")
    task=engine.fetchone("SELECT * FROM tasks WHERE task_id=%s",(tid,))
    res=_required_artifacts_for_phase(engine,tid,_recorded_form(engine,task),"smoke-test")
    assert res["ok"] is False and "manual-testing.md" in res["missing"], \
        "stale pre-entry PASS is quarantined by temporal scoping"


@requires_db
def test_flip_fires_only_on_full_close_doc_set(engine):
    """RC2: flip+notice fire only when the phase-close doc set is
    COMPLETE — a lone charter does not flip; a many-instruction set
    missing one doc does not flip."""
    tid=PREFIX+"rc2"; create_task(engine,"feature","v2test rc2 flip",PROJECT,task_id=tid)
    engine.execute("UPDATE tasks SET phase='smoke-test',status='IN_PROGRESS' WHERE task_id=%s",(tid,))
    engine.execute("INSERT INTO claims (task_id,worker_id,phase,status,created_at) VALUES (%s,'v2test-worker','smoke-test','EXECUTING',%s)",(tid,now_epoch()))
    engine.execute("INSERT INTO agents (agent_id,role,last_heartbeat) VALUES ('v2test-worker','worker',%s) ON CONFLICT (agent_id) DO UPDATE SET role='worker',last_heartbeat=%s",(now_epoch(),now_epoch()))
    # charter alone: NO flip, NO notice
    submit_artifact(engine,tid,"manual-test-charter.md",content_ref="# charter only\n",phase="smoke-test",agent_id="v2test-worker")
    assert engine.fetchone("SELECT status FROM tasks WHERE task_id=%s",(tid,))["status"]=="IN_PROGRESS", \
        "charter alone must not flip the task"
    assert engine.fetchone("SELECT 1 AS ok FROM notices WHERE task_id=%s AND notice_type='artifact_submitted_awaiting_review'",(tid,)) is None
    # the campaign go-decision alone: still no flip (go authorizes, never closes)
    fill_decision(engine,tid,"smoke-test-question","CAMPAIGN",release=True)
    assert engine.fetchone("SELECT status FROM tasks WHERE task_id=%s",(tid,))["status"]=="IN_PROGRESS", \
        "CAMPAIGN decision must not flip the task"
    # many-instruction charter: 1 of 2 evidence docs — still no flip
    engine.execute("UPDATE artifacts SET content_ref='# charter\ninstruction-count: 2\n' WHERE task_id=%s AND name='manual-test-charter.md'",(tid,))
    submit_artifact(engine,tid,"manual-test-evidence-1.md",content_ref="# ev1\n",phase="smoke-test",agent_id="v2test-worker")
    assert engine.fetchone("SELECT status FROM tasks WHERE task_id=%s",(tid,))["status"]=="IN_PROGRESS", \
        "partial evidence set must not flip the task"
    # full set: flip + notice
    submit_artifact(engine,tid,"manual-test-evidence-2.md",content_ref="# ev2\n",phase="smoke-test",agent_id="v2test-worker")
    assert engine.fetchone("SELECT status FROM tasks WHERE task_id=%s",(tid,))["status"]=="WAITING_FOR_REVIEW"
    assert engine.fetchone("SELECT 1 AS ok FROM notices WHERE task_id=%s AND notice_type='artifact_submitted_awaiting_review'",(tid,)) is not None


@requires_db
def test_fill_seam_refuses_pass_without_evidence(engine):
    """Fill seam: a test-result-review PASS on smoke-test is refused
    when evidence docs are missing; with the full set it passes."""
    tid=PREFIX+"seam"; create_task(engine,"feature","v2test fill seam",PROJECT,task_id=tid)
    engine.execute("UPDATE tasks SET phase='smoke-test',status='IN_PROGRESS' WHERE task_id=%s",(tid,))
    engine.execute("INSERT INTO claims (task_id,worker_id,phase,status,created_at) VALUES (%s,'v2test-worker','smoke-test','EXECUTING',%s)",(tid,now_epoch()))
    engine.execute("INSERT INTO agents (agent_id,role,last_heartbeat) VALUES ('v2test-worker','worker',%s) ON CONFLICT (agent_id) DO UPDATE SET role='worker',last_heartbeat=%s",(now_epoch(),now_epoch()))
    submit_artifact(engine,tid,"manual-test-charter.md",content_ref="# c\n",phase="smoke-test",agent_id="v2test-worker")
    fill_decision(engine,tid,"smoke-test-question","CAMPAIGN",release=True)
    with pytest.raises(ValueError, match="evidence document"):
        fill_decision(engine,tid,"test-result-review","PASS",release=True)
    assert engine.fetchone("SELECT count(*) AS n FROM decisions WHERE task_id=%s AND gate='test-result-review'",(tid,))["n"]==0, \
        "refused fill must leave no decision row"
    submit_artifact(engine,tid,"manual-test-evidence.md",content_ref="# evidence ok\n",phase="smoke-test",agent_id="v2test-worker")
    fill_decision(engine,tid,"test-result-review","PASS",release=True)
    assert engine.fetchone("SELECT count(*) AS n FROM decisions WHERE task_id=%s AND gate='test-result-review'",(tid,))["n"]==1


@requires_db
def test_ratify_refuses_live_declared_claim(engine):
    """RC5: a DECLARED claim whose worker already has post-grant
    activity — ratify refuses (a post-grant close needs no ratify)."""
    from workflow_app.plane import ratify
    from workflow_app.worker import log_work
    tid=PREFIX+"rc5"; create_task(engine,"feature","v2test rc5 ratify",PROJECT,task_id=tid)
    engine.execute("UPDATE tasks SET phase='fix',status='IN_PROGRESS' WHERE task_id=%s",(tid,))
    engine.execute("INSERT INTO agents (agent_id,role,last_heartbeat) VALUES ('v2test-worker','worker',%s) ON CONFLICT (agent_id) DO UPDATE SET role='worker',last_heartbeat=%s",(now_epoch(),now_epoch()))
    engine.execute("INSERT INTO claims (task_id,worker_id,phase,status,created_at) VALUES (%s,'v2test-worker','fix','DECLARED',%s)",(tid,now_epoch()-100))
    claim_id=engine.fetchone("SELECT claim_id FROM claims WHERE task_id=%s ORDER BY claim_id DESC LIMIT 1",(tid,))["claim_id"]
    # no post-grant activity: claim_state passes (task touch by create_task
    # is the TASK row, not worker activity — worklog/artifact stay empty)
    out=ratify(engine,claim_id,agent_id=None)
    assert out["checks"]["claim_state"]["ok"] is True
    # note: the first ratify GRANTS (EXECUTING); re-ratify is refused by
    # claim_state EXECUTING — so exercise the guard on a fresh DECLARED claim
    engine.execute("INSERT INTO claims (task_id,worker_id,phase,status,created_at) VALUES (%s,'v2test-worker','fix','DECLARED',%s)",(tid,now_epoch()-100))
    claim_id=engine.fetchone("SELECT claim_id FROM claims WHERE task_id=%s ORDER BY claim_id DESC LIMIT 1",(tid,))["claim_id"]
    # activity after grant: refused
    log_work(engine,tid,"worker executing mid-flight post-grant",agent_id="v2test-worker")
    out=ratify(engine,claim_id,agent_id=None)
    assert out["checks"]["claim_state"]["ok"] is False
    assert "post-grant" in out["checks"]["claim_state"]["reason"]
    assert out["ratified"] is False


@requires_db
def test_get_artifact_reads_latest_body(engine):
    """RC4: get_artifact reads the latest artifact body; a missing
    artifact is refused explicitly (evidence that never existed)."""
    from workflow_app.tools import get_artifact
    tid=PREFIX+"rc4"; create_task(engine,"feature","v2test rc4 get artifact",PROJECT,task_id=tid)
    engine.execute("UPDATE tasks SET phase='smoke-test',status='IN_PROGRESS' WHERE task_id=%s",(tid,))
    engine.execute("INSERT INTO claims (task_id,worker_id,phase,status,created_at) VALUES (%s,'v2test-worker','smoke-test','EXECUTING',%s)",(tid,now_epoch()))
    engine.execute("INSERT INTO agents (agent_id,role,last_heartbeat) VALUES ('v2test-worker','worker',%s) ON CONFLICT (agent_id) DO UPDATE SET role='worker',last_heartbeat=%s",(now_epoch(),now_epoch()))
    submit_artifact(engine,tid,"manual-test-evidence.md",content_ref="# v1\n",phase="smoke-test",agent_id="v2test-worker")
    submit_artifact(engine,tid,"manual-test-evidence.md",content_ref="# v2 body\n",phase="smoke-test",agent_id="v2test-worker")
    out=get_artifact(engine,tid,"manual-test-evidence.md")
    assert out["content"].strip()=="# v2 body", "latest version wins"
    assert out["artifact"]["name"]=="manual-test-evidence.md"
    with pytest.raises(ValueError, match="no artifact"):
        get_artifact(engine,tid,"manual-testing.md")
