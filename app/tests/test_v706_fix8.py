"""v7.0.6 fix8: narrowed earlier-artifact supersede.

2027-01-01 drift: review findings F0/F1 targeted report-impl.md text,
but the fix-phase worker could not resubmit it — backfill only accepts
a MISSING artifact, the form has no report-fix.md, and the plane may
not submit on a worker-actor phase. The current-phase claim holder may
now supersede an existing earlier report/evidence document only
(report-impl/report-test/evidence-api/manual-test-evidence family);
plan/commit-list/plane-owned artifacts keep phase strictness, and
supersede/backfill never flip WAITING_FOR_REVIEW (fix closes with
fix-commits, not with a corrected impl report — in fix the required
close set is empty, so a naive flip would fire prematurely).
"""
import hashlib
import json
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.plane import create_task
from workflow_app.roles import RoleError
from workflow_app.selftest import template_budget_report
from workflow_app.worker import submit_artifact

APP_DIR = Path(__file__).resolve().parent.parent
PROJECT = "test-fix8-project"
PREFIX = "test-fix8-"
WORKER = "fix8-worker"
OTHER = "fix8-other"
PLANE = "fix8-plane"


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
    for agent, role in ((WORKER, "worker"), (OTHER, "worker"),
                        (PLANE, "plane")):
        e.execute(
            "INSERT INTO agents (agent_id,role,last_heartbeat) "
            "VALUES (%s,%s,%s) ON CONFLICT (agent_id) DO UPDATE SET "
            "role=EXCLUDED.role,last_heartbeat=EXCLUDED.last_heartbeat",
            (agent, role, now_epoch()))
    yield e
    for t in ("notices", "inbox", "worklog", "claims", "artifacts",
              "reviews", "decisions", "qa"):
        e.execute(f"DELETE FROM {t} WHERE task_id LIKE '{PREFIX}%'")
    e.execute("DELETE FROM agents WHERE agent_id LIKE 'fix8%'")
    e.execute(f"DELETE FROM tasks WHERE task_id LIKE '{PREFIX}%'")
    e.close()


def _task(engine, suffix, phase="fix", status="IN_PROGRESS",
          claim_phase=None, claim_worker=WORKER):
    tid = PREFIX + suffix
    create_task(engine, "feature", f"fix8 {suffix}", PROJECT, task_id=tid)
    engine.execute(
        "UPDATE tasks SET phase=%s,status=%s WHERE task_id=%s",
        (phase, status, tid))
    if claim_phase:
        engine.execute(
            "INSERT INTO claims (task_id,worker_id,phase,status,created_at) "
            "VALUES (%s,%s,%s,'EXECUTING',%s)",
            (tid, claim_worker, claim_phase, now_epoch()))
    return tid


def _artifact(engine, tid, name, phase, content):
    engine.execute(
        "INSERT INTO artifacts (task_id,name,phase,kind,required,"
        "content_ref,created_at) VALUES (%s,%s,%s,'document',false,%s,%s)",
        (tid, name, phase, content, now_epoch()))


def _task_status(engine, tid):
    return engine.fetchone(
        "SELECT status FROM tasks WHERE task_id=%s", (tid,))["status"]


def _notice_count(engine, tid, notice_type):
    return engine.fetchone(
        "SELECT COUNT(*) AS n FROM notices WHERE task_id=%s "
        "AND notice_type=%s", (tid, notice_type))["n"]


@requires_db
def test_supersede_report_impl_in_fix_no_flip_then_fix_commits_closes(engine):
    tid = _task(engine, "supersede", claim_phase="fix")
    old = "# Impl report\n22 tests\n"
    _artifact(engine, tid, "report-impl.md", "impl", old)
    new = "# Impl report\n19 def test_* (22 collected)\ncarried Fn line\n"
    out = submit_artifact(engine, tid, "report-impl.md", phase="impl",
                          content_ref=new, agent_id=WORKER)
    assert out["submission"] == "supersede"
    assert out["superseded"] is True
    assert out["content_ref"] == new
    digest = hashlib.sha256(old.encode()).hexdigest()
    assert out["previous_sha256"] == digest
    audit = engine.fetchone(
        "SELECT action FROM audit_trail WHERE entity='artifact' "
        "AND entity_id=%s ORDER BY audit_id DESC LIMIT 1",
        (str(out["artifact_id"]),))
    assert audit["action"] == f"supersede:report-impl.md:prev_sha256:{digest}"
    # The empty-required-set trap: supersede alone must not close fix.
    assert _task_status(engine, tid) == "IN_PROGRESS"
    assert _notice_count(
        engine, tid, "artifact_submitted_awaiting_review") == 0
    assert _notice_count(engine, tid, "artifact_superseded") == 0

    # Fix closes with its own artifact, submitted last.
    out = submit_artifact(engine, tid, "fix-commits",
                          content_ref=json.dumps(["46695fb"]),
                          agent_id=WORKER)
    assert out["submission"] == "submit"
    assert _task_status(engine, tid) == "WAITING_FOR_REVIEW"
    assert _notice_count(
        engine, tid, "artifact_submitted_awaiting_review") == 1


@requires_db
def test_supersede_refusals_stay_narrow(engine):
    tid = _task(engine, "refuse", claim_phase="fix")
    _artifact(engine, tid, "report-impl.md", "impl", "# old\ntext\n")
    _artifact(engine, tid, "plan.md", "plan", "# plan\napproved\n")
    _artifact(engine, tid, "impl-commits", "impl", '["abc1234"]')
    _artifact(engine, tid, "report-test.md", "unit-test", "# test\nold\n")
    _artifact(engine, tid, "intake.md", "intake", "# intake\nold\n")

    # No current-phase holding claim.
    with pytest.raises(ValueError, match="no holding claim"):
        submit_artifact(engine, tid, "report-impl.md",
                        content_ref="# new\ntext\n", agent_id=OTHER)
    # Approved spec: never rewritten from a later phase.
    with pytest.raises(ValueError, match="no holding claim"):
        submit_artifact(engine, tid, "plan.md",
                        content_ref="# plan\nrewritten\n", agent_id=WORKER)
    # Commit lists keep phase strictness.
    with pytest.raises(ValueError, match="no holding claim"):
        submit_artifact(engine, tid, "impl-commits",
                        content_ref=json.dumps(["def5678"]),
                        agent_id=WORKER)
    # Later-phase artifact cannot be written from fix.
    with pytest.raises(ValueError, match="no holding claim"):
        submit_artifact(engine, tid, "report-test.md",
                        content_ref="# test\nnew\n", agent_id=WORKER)
    # Plane caller on a worker-actor phase.
    with pytest.raises(RoleError, match="only the claimed worker"):
        submit_artifact(engine, tid, "report-impl.md",
                        content_ref="# new\ntext\n", agent_id=PLANE)
    # Plane-owned intake: worker barred; plane barred off its phase.
    with pytest.raises(ValueError, match="plane-owned"):
        submit_artifact(engine, tid, "intake.md",
                        content_ref="# intake\nnew\n", agent_id=WORKER)
    with pytest.raises(ValueError, match="current phase"):
        submit_artifact(engine, tid, "intake.md",
                        content_ref="# intake\nnew\n", agent_id=PLANE)
    # Refusals wrote nothing.
    row = engine.fetchone(
        "SELECT content_ref FROM artifacts WHERE task_id=%s "
        "AND name='report-impl.md'", (tid,))
    assert row["content_ref"] == "# old\ntext\n"
    assert _task_status(engine, tid) == "IN_PROGRESS"


@requires_db
def test_backfill_missing_earlier_artifact_still_works_no_flip(engine):
    tid = _task(engine, "backfill", claim_phase="fix")
    out = submit_artifact(engine, tid, "report-impl.md",
                          content_ref="# Impl report\nbackfilled\n",
                          agent_id=WORKER)
    assert out["submission"] == "backfill"
    assert out["backfilled"] is True
    assert _task_status(engine, tid) == "IN_PROGRESS"
    assert _notice_count(
        engine, tid, "artifact_submitted_awaiting_review") == 0
    audit = engine.fetchone(
        "SELECT action FROM audit_trail WHERE entity='artifact' "
        "AND entity_id=%s ORDER BY audit_id DESC LIMIT 1",
        (str(out["artifact_id"]),))
    assert audit["action"] == "backfill:report-impl.md"

    # Importer shape: missing impl-commits backfilled from unit-test.
    tid2 = _task(engine, "backfill2", phase="unit-test",
                 claim_phase="unit-test")
    out = submit_artifact(engine, tid2, "impl-commits",
                          content_ref=json.dumps(["abc1234"]),
                          agent_id=WORKER)
    assert out["submission"] == "backfill"
    assert _task_status(engine, tid2) == "IN_PROGRESS"
    assert _notice_count(
        engine, tid2, "artifact_submitted_awaiting_review") == 0


@requires_db
def test_supersede_while_waiting_for_review_notices_plane(engine):
    tid = _task(engine, "waiting", status="WAITING_FOR_REVIEW",
                claim_phase="fix")
    _artifact(engine, tid, "report-impl.md", "impl", "# old\ntext\n")
    out = submit_artifact(engine, tid, "report-impl.md",
                          content_ref="# corrected\ntext\n",
                          agent_id=WORKER)
    assert out["submission"] == "supersede"
    assert _task_status(engine, tid) == "WAITING_FOR_REVIEW"
    assert _notice_count(engine, tid, "artifact_superseded") == 1
    assert _notice_count(
        engine, tid, "artifact_submitted_awaiting_review") == 0
    notice = engine.fetchone(
        "SELECT body FROM notices WHERE task_id=%s "
        "AND notice_type='artifact_superseded'", (tid,))
    body = notice["body"]
    if isinstance(body, str):
        body = json.loads(body)
    assert body["artifact"] == "report-impl.md"
    assert body["previous_sha256"] == out["previous_sha256"]
    assert "not a phase close" in body["instruction"]


def test_supersede_templates_and_migration():
    data = json.loads((APP_DIR / "seeds" / "agent_roles.json").read_text())
    templates = {r["name"]: r["template"] for r in data["agent_roles"]}
    assert "supersede the earlier report during fix" in templates["plane"]
    # Prompt-audit #16: re-verify instruction rides the notice body.
    assert "artifact_superseded = re-verify" not in templates["plane"]
    assert "supersede the earlier report/evidence artifact during fix" \
        in templates["worker"]
    assert "fix-commits last to close" in templates["worker"]
    assert "supersede never flips WAITING_FOR_REVIEW" \
        in templates["worker"]
    up = (APP_DIR / "migrations"
          / "0056_supersede_report_artifact_templates.up.sql").read_text()
    down = (APP_DIR / "migrations"
            / "0056_supersede_report_artifact_templates.down.sql").read_text()
    assert "supersede the earlier report" in up
    assert "supersede the earlier report" in down
    assert template_budget_report(APP_DIR)["warnings"] == []
