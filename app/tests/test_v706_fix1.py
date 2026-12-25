import pytest
from pathlib import Path
from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.plane import create_task, request_review
from workflow_app.worker import derive_review_verdict, record_review
from workflow_app.roles import force_deregister, RoleError
from workflow_app.assembly import compose_assembled_instruction
from workflow_app.selftest import static_budget_report
APP=Path(__file__).resolve().parents[1]; PROJECT="test-fix1-project"; PREFIX="test-fix1-"
def _db():
    try:
        e=connect(load_config().db_dsn); ok=e.health().get("ok"); e.close(); return bool(ok)
    except Exception: return False
requires_db=pytest.mark.skipif(not _db(),reason="no local Postgres")
@pytest.fixture()
def engine():
    e=connect(load_config().db_dsn)
    e.execute("INSERT INTO projects (project_id,name) VALUES (%s,%s) ON CONFLICT DO NOTHING",(PROJECT,PROJECT))
    e.execute("INSERT INTO projects (project_id,name) VALUES ('test-fix1-other','x') ON CONFLICT DO NOTHING")
    yield e
    for t in ("notices","inbox","claims","artifacts","reviews","decisions","qa"):
        e.execute(f"DELETE FROM {t} WHERE task_id LIKE '{PREFIX}%'")
    e.execute("DELETE FROM agents WHERE agent_id LIKE 'fix1%'")
    e.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'"); e.close()

def test_severity_and_statics():
    assert derive_review_verdict([{"severity":"minor"}])[0]=="PASS"
    assert derive_review_verdict([{"severity":"blocker"}])[0]=="FAIL"
    assert derive_review_verdict([{"severity":"minor","waiver":True}])[0]=="FAIL"
    assert derive_review_verdict([{"severity":"minor","waiver":True,"filled_by":"human"}])[0]=="PASS"
    assert not static_budget_report(APP)["warnings"]
    for p in list((APP/"bootstrap/commands").glob("*.md"))+list((APP/"bootstrap/codex/skills").glob("*/SKILL.md")):
        assert "Slotted instruction:" in p.read_text()
    assert "v7.0.6 fix1" in (APP/"AGENTS.md").read_text()

@requires_db
def test_actor_check_human_bypass_and_severity_record(engine):
    tid=PREFIX+"a"; create_task(engine,"feature","fix1",PROJECT,task_id=tid)
    with pytest.raises(ValueError,match="not 'review-subagent'"):
        request_review(engine,tid,"plan",base_commit="a",head_commit="b")
    slot=request_review(engine,tid,"plan",base_commit="a",head_commit="b",human_order=True)
    with pytest.raises(ValueError,match="auto-verdict is FAIL"):
        record_review(engine,slot["review_id"],"PASS",[{"severity":"major","text":"x"}],run_id="r1")
    rec=record_review(engine,slot["review_id"],"FAIL",[{"severity":"major","text":"x"}],run_id="r1")
    assert rec["verdict"]=="FAIL"

@requires_db
def test_deregister_and_assembled_scope(engine):
    engine.execute("INSERT INTO agents (agent_id,role,project_id) VALUES ('fix1-plane','plane',%s) ON CONFLICT (agent_id) DO UPDATE SET role='plane',project_id=%s",(PROJECT,PROJECT))
    engine.execute("INSERT INTO agents (agent_id,role,project_id) VALUES ('fix1-other','plane','test-fix1-other') ON CONFLICT (agent_id) DO UPDATE SET project_id='test-fix1-other'")
    tid=PREFIX+"b"; create_task(engine,"feature","fix1",PROJECT,task_id=tid)
    assert tid in compose_assembled_instruction(engine,"worker",tid,"fix1-plane")
    with pytest.raises(ValueError,match="cross-project"):
        compose_assembled_instruction(engine,"worker",tid,"fix1-other")
    with pytest.raises(RoleError):
        force_deregister(engine,"fix1-plane",actor="plane")
    assert force_deregister(engine,"fix1-plane")["deregistered"]
