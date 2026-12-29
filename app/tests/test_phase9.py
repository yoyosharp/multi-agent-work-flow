"""Phase 9 tests: the .history/ → DB import, the mandatory backup, and the
rollback (restore). All against a scratch database (``workflow_import_test``),
never the live dev DB and never the live .history/ — the import reads only
the synthetic fixture in ``tests/fixtures/history/``.

The fixture's expected import: tasks 3, claims 4, decisions 6, reviews 5,
qa 4, worklog 20, artifacts 3, inbox 2, notices 2. One task skipped
(ambiguous form signals). Four artifacts missing: brief-impl.md (feature,
charter), impl-commits (feature, impl), TEST_-commits (feature, unit-test),
impl-commits (bugfix, impl) — the commit lists are dropped from the import
(approved decision 3), so the feature and bugfix tasks list them as missing
and the plane re-records them through the production tools. One file
unmatched (notes.txt). See ``tests/fixtures/history/README.md``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from workflow_app.backup import create_backup, read_manifest, restore_backup
from workflow_app.config import Config, load_config
from workflow_app.db import connect
from workflow_app.history_import import import_history
from workflow_app.selftest import create_scratch_db, drop_scratch_db, ensure_template_db
from workflow_app.update import apply_migrations
from workflow_app.plane import ratify, request_review, transition
from workflow_app.roles import declare_role
from workflow_app.seeds import apply_seeds
from workflow_app.static_manifest import app_binary_path
from workflow_app.worker import claim, record_review, submit_artifact

APP_DIR = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = APP_DIR / "migrations"
SEEDS_DIR = APP_DIR / "seeds"
FIXTURE_DIR = APP_DIR / "tests" / "fixtures" / "history"
REAL_FIXTURE_DIR = APP_DIR / "tests" / "fixtures" / "history-real"
PROJECT = "test-phase9"
PROJECT_REAL = "test-phase9-real"
SCRATCH_DB = "workflow_import_test"

FEATURE = "2026-12-01-synth-feature-1"
BUGFIX = "2026-12-02-synth-bugfix-1"
REVIEW = "2026-12-03-synth-review-1"
UNKNOWN = "2026-12-04-synth-unknown-1"

REAL_FEATURE = "2026-12-05-real-feature-1"
REAL_BUGFIX = "2026-12-06-real-bugfix-1"
REAL_REVIEW = "2026-12-07-real-review-1"
REAL_UNKNOWN = "2026-12-08-real-unknown-1"


def _scratch_dsn() -> str:
    # _replace_db preserves a socket DSN's ?host=<dir> query — a plain
    # rsplit("/") would eat the socket path and point at a dead socket.
    from workflow_app.selftest import _replace_db

    return _replace_db(load_config().db_dsn, SCRATCH_DB)


def _create_scratch_db() -> None:
    """A fresh scratch DB, created as the DSN user (no privilege
    escalation — see workflow_app.selftest.create_scratch_db)."""
    create_scratch_db(load_config().db_dsn, SCRATCH_DB)


def _drop_scratch_db() -> None:
    drop_scratch_db(load_config().db_dsn, SCRATCH_DB)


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


def _setup_scratch() -> tuple[object, Config]:
    """A fresh scratch DB with the schema, the seeds, and the project."""
    create_scratch_db(load_config().db_dsn, SCRATCH_DB,
                      template=ensure_template_db(load_config().db_dsn, APP_DIR))
    config = Config(db_dsn=_scratch_dsn())
    engine = connect(config.db_dsn)
    engine.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING",
        (PROJECT, PROJECT),
    )
    engine.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING",
        (PROJECT_REAL, PROJECT_REAL),
    )
    return engine, config


@pytest.fixture()
def scratch(tmp_path):
    engine, config = _setup_scratch()
    try:
        yield engine, config, tmp_path
    finally:
        engine.close()
        _drop_scratch_db()


def _count(engine, table: str, task_id: str | None = None) -> int:
    if task_id is None:
        row = engine.fetchone(f"SELECT COUNT(*) AS n FROM {table}")
    else:
        row = engine.fetchone(
            f"SELECT COUNT(*) AS n FROM {table} WHERE task_id = %s", (task_id,))
    return int(row["n"])


def _task(engine, task_id: str) -> dict:
    return engine.fetchone(
        "SELECT task_id, form_id, status, phase, goal FROM tasks WHERE task_id = %s",
        (task_id,),
    )


@requires_db
def test_backup_creates_manifest_and_dump(scratch) -> None:
    engine, config, tmp_path = scratch
    backup_dir = tmp_path / "backup-1"
    manifest = create_backup(engine, config, backup_dir)
    assert (backup_dir / "db.dump").is_file()
    assert (backup_dir / "manifest.json").is_file()
    assert manifest["db_name"] == SCRATCH_DB
    assert manifest["dump_sha256"]
    assert "0009_import_receipts" in manifest["applied_migrations"]
    assert manifest["row_counts"]["tasks"] == 0
    # The manifest validates: the dump checksum is checked on read.
    assert read_manifest(backup_dir)["db_name"] == SCRATCH_DB
    # A non-empty directory is never silently overwritten.
    with pytest.raises(ValueError, match="not empty"):
        create_backup(engine, config, backup_dir)


@requires_db
def test_import_refuses_without_backup(scratch) -> None:
    engine, config, tmp_path = scratch
    with pytest.raises(ValueError, match="no backup manifest"):
        import_history(engine, FIXTURE_DIR, PROJECT, tmp_path / "no-such-backup")
    # A corrupt backup (a manifest without a dump) is refused too.
    bad = tmp_path / "bad-backup"
    bad.mkdir()
    (bad / "manifest.json").write_text(
        json.dumps({"app_version": "7.0.0a0", "db_name": SCRATCH_DB,
                    "dump_file": "db.dump", "dump_sha256": "deadbeef"}),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="dump file is missing"):
        import_history(engine, FIXTURE_DIR, PROJECT, bad)


@requires_db
def test_import_fixture_counts_and_receipt(scratch) -> None:
    engine, config, tmp_path = scratch
    backup_dir = tmp_path / "backup"
    create_backup(engine, config, backup_dir)
    report = import_history(engine, FIXTURE_DIR, PROJECT, backup_dir)

    assert report["imported"] is True
    assert report["counts"] == {
        "tasks": 3, "claims": 4, "decisions": 6, "reviews": 5, "qa": 4,
        "worklog": 20, "artifacts": 3, "inbox": 2, "notices": 2,
    }
    assert report["workers"] == ["worker-synth-1", "worker-synth-2"]
    assert report["not_read"] == ["qa.md", "review.md", "worklog.md", "workers.md"]

    # The skipped task is the ambiguous one; nothing else was skipped.
    assert len(report["skipped"]) == 1
    assert report["skipped"][0]["task_id"] == UNKNOWN
    assert "ambiguous" in report["skipped"][0]["reason"]
    # The missing artifacts are listed, not silent: the charter brief for
    # the feature, and the commit lists the import drops (approved
    # decision 3) — the feature's impl and TEST_ lists, the bugfix's impl
    # list. The review task is complete through adjudication.
    assert report["missing"] == [
        {"task_id": FEATURE, "artifact": "brief-impl.md", "phase": "charter"},
        {"task_id": FEATURE, "artifact": "impl-commits", "phase": "impl"},
        {"task_id": FEATURE, "artifact": "TEST_-commits", "phase": "unit-test"},
        {"task_id": BUGFIX, "artifact": "impl-commits", "phase": "impl"},
    ]
    assert report["unmatched_files"] == [{"task_id": FEATURE, "file": "notes.txt"}]

    # The task rows: status from the TASK_LIST heading, phase from the last
    # worklog marker, form inferred from the entry.
    feature = _task(engine, FEATURE)
    assert (feature["form_id"], feature["status"], feature["phase"]) == (
        "feature", "DELIVERED", "delivered")
    bugfix = _task(engine, BUGFIX)
    assert (bugfix["form_id"], bugfix["status"], bugfix["phase"]) == (
        "bugfix", "IN_PROGRESS", "impl")
    review = _task(engine, REVIEW)
    assert (review["form_id"], review["status"], review["phase"]) == (
        "snippet-review", "IN_REVIEW", "adjudication")
    assert _task(engine, UNKNOWN) is None

    # The live claim restores as EXECUTING; earlier/terminal claims as RELEASED.
    claims = engine.fetchall(
        "SELECT phase, status FROM claims WHERE task_id = %s ORDER BY claim_id", (BUGFIX,))
    assert [(c["phase"], c["status"]) for c in claims] == [("impl", "EXECUTING")]
    claims = engine.fetchall(
        "SELECT phase, status FROM claims WHERE task_id = %s ORDER BY claim_id", (FEATURE,))
    assert all(c["status"] == "RELEASED" for c in claims) and len(claims) == 2
    claims = engine.fetchall(
        "SELECT phase, status FROM claims WHERE task_id = %s ORDER BY claim_id", (REVIEW,))
    assert [(c["phase"], c["status"]) for c in claims] == [("review-pass-1", "RELEASED")]

    # Decisions are RELEASED (acted on in v6); the review findings landed.
    assert _count(engine, "decisions", FEATURE) == 4
    assert _count(engine, "reviews", FEATURE) == 4
    findings = json.loads(engine.fetchone(
        "SELECT findings FROM reviews WHERE task_id = %s AND phase = 'section-3-1'",
        (FEATURE,))["findings"])
    assert findings == [{"finding": "F1", "text": "the synthetic impl misses a null check",
                         "verdict": "FIX"}]
    assert _count(engine, "qa", REVIEW) == 1
    assert engine.fetchone(
        "SELECT status FROM qa WHERE task_id = %s", (REVIEW,))["status"] == "OPEN"

    # The receipt and the audit row are in the DB.
    receipt = engine.fetchone(
        "SELECT * FROM import_receipts WHERE project_id = %s", (PROJECT,))
    assert receipt is not None and receipt["status"] == "completed"
    assert json.loads(receipt["counts"])["tasks"] == 3
    assert engine.fetchone(
        "SELECT 1 AS ok FROM audit_trail WHERE entity = 'import' AND action = 'history-import'"
    ) is not None


@requires_db
def test_import_is_one_time_only(scratch) -> None:
    engine, config, tmp_path = scratch
    backup_dir = tmp_path / "backup"
    create_backup(engine, config, backup_dir)
    import_history(engine, FIXTURE_DIR, PROJECT, backup_dir)
    with pytest.raises(ValueError, match="already imported"):
        import_history(engine, FIXTURE_DIR, PROJECT, backup_dir)
    assert _count(engine, "tasks") == 3


@requires_db
def test_imported_tasks_continue(scratch) -> None:
    engine, config, tmp_path = scratch
    backup_dir = tmp_path / "backup"
    create_backup(engine, config, backup_dir)
    import_history(engine, FIXTURE_DIR, PROJECT, backup_dir)

    plane = declare_role(engine, "plane", pid=92000, harness="test", project_id=PROJECT)["agent_id"]
    worker = declare_role(engine, "worker", pid=92001, harness="test",
                          task_id=BUGFIX)["agent_id"]

    # The bugfix at impl cannot leave impl yet: the import drops the commit
    # lists (approved decision 3), so impl-commits is missing and the gate
    # refuses first on the artifact, not on the review.
    with pytest.raises(ValueError, match="missing required artifacts: impl-commits"):
        transition(engine, BUGFIX, "section-3-1", agent_id=plane)

    # The recovery path is the production tools: a fresh worker re-adopts
    # the phase. The imported claim names worker-synth-1, which never
    # heartbeats, so the claim is stale by both liveness signals and the
    # new claim takes it over atomically; the plane ratifies it.
    new_claim = claim(engine, BUGFIX, "impl",
                      resource_tokens=["src/auth/", "src/login/"],
                      reason="re-adopt the imported impl claim to re-record the commit list",
                      agent_id=worker)
    assert new_claim["granted"] is True
    assert engine.fetchone(
        "SELECT status FROM claims WHERE task_id = %s AND worker_id = 'worker-synth-1'",
        (BUGFIX,))["status"] == "STALE"
    granted = ratify(engine, new_claim["claim_id"], agent_id=plane)
    assert granted["ratified"] is True and granted["status"] == "EXECUTING"
    # The commit list is re-recorded from the fixture's commits.md
    # (impl: 111aaa) as a JSON SHA list, through submit_artifact.
    row = submit_artifact(engine, BUGFIX, "impl-commits",
                          content_ref='["111aaa"]', agent_id=worker)
    assert row["name"] == "impl-commits"

    # Now the artifact check passes and the gate refuses: the §3.1 review
    # has not passed. The gate refuses (fail-closed on imported state).
    with pytest.raises(ValueError, match="no PASS review"):
        transition(engine, BUGFIX, "section-3-1", agent_id=plane)
    # The §3.1 review passes through the production tools; then it moves.
    slot = request_review(engine, BUGFIX, "section-3-1", agent_id=plane)
    recorded = record_review(engine, slot["review_id"], "PASS",
                             [{"finding": "F1", "verdict": "FIX"}], agent_id=plane, run_id="import-review")
    assert recorded["verdict"] == "PASS"
    moved = transition(engine, BUGFIX, "section-3-1", agent_id=plane)
    assert moved["phase"] == "section-3-1" and moved["status"] == "IN_REVIEW"
    # The move released the re-adopted EXECUTING claim for impl (the
    # latest claim for the phase; the imported one went STALE at takeover).
    assert engine.fetchone(
        "SELECT status FROM claims WHERE task_id = %s AND phase = 'impl' "
        "ORDER BY claim_id DESC LIMIT 1",
        (BUGFIX,))["status"] == "RELEASED"

    # The review task at adjudication can move: its gate was decided
    # (TASK_LIST `Gate: adjudication-gate FIX`, imported RELEASED).
    moved = transition(engine, REVIEW, "fix-handling", agent_id=plane)
    assert moved["phase"] == "fix-handling" and moved["status"] == "IN_REVIEW"


@requires_db
def test_restore_returns_pre_import_state_and_reimport_works(scratch) -> None:
    engine, config, tmp_path = scratch
    backup_dir = tmp_path / "backup"
    create_backup(engine, config, backup_dir)
    import_history(engine, FIXTURE_DIR, PROJECT, backup_dir)
    assert _count(engine, "tasks") == 3

    # Restore refuses without --confirm (it replaces the database).
    with pytest.raises(ValueError, match="--confirm"):
        restore_backup(config, backup_dir, confirm=False)
    report = restore_backup(config, backup_dir, confirm=True)
    assert report["restored"] is True

    # The imported tasks and the receipt are gone (the dump predates them).
    assert _count(engine, "tasks") == 0
    assert engine.fetchone(
        "SELECT 1 AS ok FROM import_receipts WHERE project_id = %s", (PROJECT,)) is None
    # The one-time rule is lifted by the restore: a re-import succeeds.
    report = import_history(engine, FIXTURE_DIR, PROJECT, backup_dir)
    assert report["counts"]["tasks"] == 3


@requires_db
def test_cli_backup_import_restore_end_to_end(scratch, tmp_path) -> None:
    """The CLI commands, as the operator runs them, against the scratch DB."""
    engine, config, _ = scratch
    engine.close()
    env = dict(os.environ, WORKFLOW_DB_DSN=_scratch_dsn())
    # The CLI binary lives next to the interpreter running the tests —
    # derive it from sys.executable, not from a hardcoded venv path: the
    # venv is at the repo root on the dev VM and at app/.venv on a
    # README-layout install.
    venv_bin = Path(app_binary_path())
    backup_dir = tmp_path / "cli-backup"

    result = subprocess.run(
        [str(venv_bin), "backup", "--out", str(backup_dir)],
        capture_output=True, text=True, env=env, timeout=120)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["db_name"] == SCRATCH_DB

    result = subprocess.run(
        [str(venv_bin), "import-history", "--history", str(FIXTURE_DIR),
         "--project-id", PROJECT, "--backup", str(backup_dir)],
        capture_output=True, text=True, env=env, timeout=120)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["counts"]["tasks"] == 3

    # A second import through the CLI is refused (one-time only).
    result = subprocess.run(
        [str(venv_bin), "import-history", "--history", str(FIXTURE_DIR),
         "--project-id", PROJECT, "--backup", str(backup_dir)],
        capture_output=True, text=True, env=env, timeout=120)
    assert result.returncode == 1
    assert "already imported" in result.stderr

    result = subprocess.run(
        [str(venv_bin), "restore", "--backup", str(backup_dir), "--confirm"],
        capture_output=True, text=True, env=env, timeout=120)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["restored"] is True


@requires_db
def test_import_real_fixture_counts_and_receipt(scratch) -> None:
    """The real-dialect fixture: annotated headings (S2/S3/S5), Desc goals,
    header-less pipe tables, verdict-table manual-testing, the three inbox
    dialects + SHUTDOWN, chunked notices. Carved from the dialect audit,
    not from the live .history/."""
    engine, config, tmp_path = scratch
    backup_dir = tmp_path / "backup-real"
    create_backup(engine, config, backup_dir)
    report = import_history(engine, REAL_FIXTURE_DIR, PROJECT_REAL, backup_dir)

    assert report["imported"] is True
    assert report["counts"] == {
        "tasks": 3, "claims": 5, "decisions": 1, "reviews": 2, "qa": 4,
        "worklog": 7, "artifacts": 4, "inbox": 5, "notices": 2,
    }
    assert report["workers"] == ["worker-real-1", "worker-real-2", "worker-real-3"]
    assert report["not_read"] == ["qa.md", "review.md", "worklog.md", "workers.md"]

    # The skipped task is the ambiguous one; nothing else was skipped.
    assert len(report["skipped"]) == 1
    assert report["skipped"][0]["task_id"] == REAL_UNKNOWN
    assert "ambiguous" in report["skipped"][0]["reason"]
    # The missing artifacts are the dropped commit lists only.
    assert report["missing"] == [
        {"task_id": REAL_FEATURE, "artifact": "impl-commits", "phase": "impl"},
        {"task_id": REAL_FEATURE, "artifact": "TEST_-commits", "phase": "unit-test"},
        {"task_id": REAL_BUGFIX, "artifact": "impl-commits", "phase": "impl"},
    ]
    assert report["unmatched_files"] == [{"task_id": REAL_FEATURE, "file": "notes.txt"}]
    # One fuzzy-time note per bold/dash worklog entry (7 entries).
    assert len(report["notes"]) == 7
    assert all("fuzzy time" in note for note in report["notes"])

    # Task rows: status from the annotated heading, phase from the workers
    # table (walked forward to the status's phase when the task moved on).
    feature = _task(engine, REAL_FEATURE)
    assert (feature["form_id"], feature["status"], feature["phase"]) == (
        "feature", "DELIVERED", "delivered")
    bugfix = _task(engine, REAL_BUGFIX)
    assert (bugfix["form_id"], bugfix["status"], bugfix["phase"]) == (
        "bugfix", "IN_PROGRESS", "impl")
    review = _task(engine, REAL_REVIEW)
    assert (review["form_id"], review["status"], review["phase"]) == (
        "snippet-review", "IN_REVIEW", "adjudication")
    assert _task(engine, REAL_UNKNOWN) is None

    # Claims: the workers-table rows, the parenthetical stripped and the
    # "review" label mapped to review-pass-1.
    claims = engine.fetchall(
        "SELECT phase, status FROM claims WHERE task_id = %s ORDER BY claim_id", (REAL_FEATURE,))
    assert [(c["phase"], c["status"]) for c in claims] == [
        ("impl", "RELEASED"), ("fix", "RELEASED"), ("unit-test", "RELEASED")]
    claims = engine.fetchall(
        "SELECT phase, status FROM claims WHERE task_id = %s ORDER BY claim_id", (REAL_BUGFIX,))
    assert [(c["phase"], c["status"]) for c in claims] == [("impl", "EXECUTING")]
    claims = engine.fetchall(
        "SELECT phase, status FROM claims WHERE task_id = %s ORDER BY claim_id", (REAL_REVIEW,))
    assert [(c["phase"], c["status"]) for c in claims] == [("review-pass-1", "RELEASED")]

    # The verdict-table manual-testing PASS became the feature's decision;
    # the review findings landed with their resolutions.
    assert _count(engine, "decisions", REAL_FEATURE) == 1
    assert engine.fetchone(
        "SELECT verdict FROM decisions WHERE task_id = %s", (REAL_FEATURE,))["verdict"] == "PASS"
    findings = json.loads(engine.fetchone(
        "SELECT findings FROM reviews WHERE task_id = %s AND phase = 'adjudication'",
        (REAL_REVIEW,))["findings"])
    assert findings == [
        {"finding": "F1", "text": "the snippet lacks input validation", "verdict": "FIX"},
        {"finding": "F2", "text": "the error message could be clearer", "verdict": "DEFER"},
    ]
    # The unanswered qa row stays OPEN; the A1 row continued Q1's answer.
    assert engine.fetchone(
        "SELECT status FROM qa WHERE task_id = %s", (REAL_REVIEW,))["status"] == "OPEN"
    assert "existing schema" in engine.fetchone(
        "SELECT answer FROM qa WHERE task_id = %s ORDER BY qa_id LIMIT 1",
        (REAL_FEATURE,))["answer"]

    # Inbox: all three real dialects + SHUTDOWN + the old top-level row.
    inbox = engine.fetchall(
        "SELECT message_type, status FROM inbox WHERE task_id = %s ORDER BY inbox_id",
        (REAL_BUGFIX,))
    assert [(r["message_type"], r["status"]) for r in inbox] == [
        ("message", "RELEASED"), ("decision", "RELEASED")]
    inbox = engine.fetchall(
        "SELECT message_type, status FROM inbox WHERE task_id = %s ORDER BY inbox_id",
        (REAL_REVIEW,))
    assert [(r["message_type"], r["status"]) for r in inbox] == [
        ("shutdown", "RELEASED"), ("message", "RELEASED")]
    assert _count(engine, "inbox", REAL_FEATURE) == 1

    # Notices: chunked heads with structured bodies, not per-line skips.
    notices = engine.fetchall(
        "SELECT notice_type, is_pending, body FROM notices ORDER BY notice_id")
    assert [(n["notice_type"], n["is_pending"]) for n in notices] == [
        ("overdue", True), ("diff", False)]
    assert json.loads(notices[0]["body"])["changed"] == [REAL_FEATURE]
    assert json.loads(notices[0]["body"])["rows"] == [
        {"row": 1, "worker": "worker-real-1", "phase": "impl", "arc": "RELEASED"}]
    assert json.loads(notices[0]["body"])["raw"] == ["fresh-unverified"]
    assert json.loads(notices[1]["body"])["evidence"][0]["sha"].startswith("111a")

    # The receipt is in the DB.
    receipt = engine.fetchone(
        "SELECT * FROM import_receipts WHERE project_id = %s", (PROJECT_REAL,))
    assert receipt is not None and receipt["status"] == "completed"
    assert json.loads(receipt["counts"])["tasks"] == 3
