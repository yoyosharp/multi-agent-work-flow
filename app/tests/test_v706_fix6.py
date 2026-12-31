"""v7.0.6 fix6: one ratification per phase.

Re-ratifying an EXECUTING claim, a phase already ratified, or a live
DECLARED claim with post-grant activity must no-op/refuse WITHOUT
DENY/revoke (2026-12-31 incident: plane re-ratified unit-test claim 62,
it was DENIED + revoke queued, closecheck then failed with no holding
claim and the task froze)."""
import json

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.plane import create_task, ratify
from workflow_app.worker import log_work

PROJECT = "test-fix6-project"
PREFIX = "test-fix6-"


def _db():
    try:
        e = connect(load_config().db_dsn)
        ok = e.health().get("ok")
        e.close()
        return bool(ok)
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db(), reason="no local Postgres")


@pytest.fixture()
def engine():
    e = connect(load_config().db_dsn)
    e.execute(
        "INSERT INTO projects (project_id,name) VALUES (%s,%s) "
        "ON CONFLICT DO NOTHING", (PROJECT, PROJECT))
    yield e
    for t in ("notices", "inbox", "worklog", "claims", "artifacts",
              "reviews", "decisions", "qa"):
        e.execute(f"DELETE FROM {t} WHERE task_id LIKE '{PREFIX}%'")
    e.execute("DELETE FROM agents WHERE agent_id LIKE 'fix6%'")
    e.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'")
    e.close()


def _task_claim(engine, suffix, status="DECLARED", age=100):
    tid = PREFIX + suffix
    create_task(engine, "feature", f"fix6 {suffix}", PROJECT, task_id=tid)
    engine.execute(
        "UPDATE tasks SET phase='unit-test',status='IN_PROGRESS' "
        "WHERE task_id=%s", (tid,))
    engine.execute(
        "INSERT INTO agents (agent_id,role,last_heartbeat) "
        "VALUES ('fix6-worker','worker',%s) ON CONFLICT (agent_id) "
        "DO UPDATE SET role='worker',last_heartbeat=%s",
        (now_epoch(), now_epoch()))
    engine.execute(
        "INSERT INTO claims (task_id,worker_id,phase,status,created_at) "
        "VALUES (%s,'fix6-worker','unit-test',%s,%s)",
        (tid, status, now_epoch() - age))
    claim_id = engine.fetchone(
        "SELECT claim_id FROM claims WHERE task_id=%s "
        "ORDER BY claim_id DESC LIMIT 1", (tid,))["claim_id"]
    return tid, claim_id


def _status(engine, claim_id):
    return engine.fetchone(
        "SELECT status FROM claims WHERE claim_id=%s",
        (claim_id,))["status"]


def _revoke_count(engine, tid):
    n = 0
    for r in engine.fetchall(
            "SELECT body FROM notices WHERE task_id=%s "
            "AND notice_type='claim_change'", (tid,)):
        body = r["body"]
        if isinstance(body, str):
            body = json.loads(body)
        if body.get("event") == "revoke":
            n += 1
    return n


@requires_db
def test_reratify_executing_claim_is_noop(engine):
    tid, claim_id = _task_claim(engine, "exec", status="EXECUTING")
    out = ratify(engine, claim_id, agent_id=None)
    assert out["ratified"] is True
    assert out["already_ratified"] is True
    assert out["status"] == "EXECUTING"
    assert _status(engine, claim_id) == "EXECUTING"
    assert _revoke_count(engine, tid) == 0


@requires_db
def test_ratify_live_declared_post_grant_no_deny(engine):
    """The claim-62 shape: worker claimed, already submitted/logged,
    plane ratifies late — claim must survive for closecheck."""
    tid, claim_id = _task_claim(engine, "live")
    log_work(engine, tid, "submitted test-commits post-grant",
             agent_id="fix6-worker")
    out = ratify(engine, claim_id, agent_id=None)
    assert out["ratified"] is False
    assert out["already_ratified"] is True
    assert "post-grant" in out["reason"]
    assert _status(engine, claim_id) == "DECLARED"  # not DENIED
    assert _revoke_count(engine, tid) == 0


@requires_db
def test_second_claim_same_phase_after_ratify_no_deny(engine):
    tid, first = _task_claim(engine, "twice", status="EXECUTING")
    engine.execute(
        "INSERT INTO claims (task_id,worker_id,phase,status,created_at) "
        "VALUES (%s,'fix6-worker','unit-test','DECLARED',%s)",
        (tid, now_epoch()))
    second = engine.fetchone(
        "SELECT claim_id FROM claims WHERE task_id=%s "
        "ORDER BY claim_id DESC LIMIT 1", (tid,))["claim_id"]
    out = ratify(engine, second, agent_id=None)
    assert out["ratified"] is False
    assert "one ratification per phase" in out["reason"]
    assert _status(engine, second) == "DECLARED"
    assert _status(engine, first) == "EXECUTING"
    assert _revoke_count(engine, tid) == 0
