"""Phase 9 tests: the .history/ → DB import, the mandatory backup, and the
rollback (restore). All against a scratch database (``workflow_import_test``),
never the live dev DB and never the live .history/ — the import reads only
the synthetic fixture in ``tests/fixtures/history/``.

The fixture's expected import: tasks 3, claims 4, decisions 6, reviews 5,
qa 4, worklog 20, artifacts 6, inbox 2, notices 2. One task skipped
(ambiguous form signals), one artifact missing (brief-impl.md), one file
unmatched (notes.txt). See ``tests/fixtures/history/README.md``.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from workflow_app.backup import create_backup, read_manifest, restore_backup
from workflow_app.config import Config, load_config
from workflow_app.db import connect
from workflow_app.history_import import import_history
from workflow_app.migrate import apply_migrations
from workflow_app.plane import request_review, transition
from workflow_app.roles import declare_role
from workflow_app.seeds import apply_seeds
from workflow_app.worker import record_review

APP_DIR = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = APP_DIR / "migrations"
SEEDS_DIR = APP_DIR / "seeds"
FIXTURE_DIR = APP_DIR / "tests" / "fixtures" / "history"
PROJECT = "test-phase9"
SCRATCH_DB = "workflow_import_test"

FEATURE = "2026-12-01-synth-feature-1"
BUGFIX = "2026-12-02-synth-bugfix-1"
REVIEW = "2026-12-03-synth-review-1"
UNKNOWN = "2026-12-04-synth-unknown-1"


def _scratch_dsn() -> str:
    return f"postgresql://workflow@localhost:5432/{SCRATCH_DB}"


def _create_scratch_db() -> None:
    subprocess.run(
        ["sudo", "-n", "-u", "postgres", "dropdb", "--if-exists", SCRATCH_DB],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["sudo", "-n", "-u", "postgres", "createdb", "-O", "workflow", SCRATCH_DB],
        check=True, capture_output=True,
    )


def _drop_scratch_db() -> None:
    subprocess.run(
        ["sudo", "-n", "-u", "postgres", "dropdb", "--if-exists", SCRATCH_DB],
        check=True, capture_output=True,
    )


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
    _create_scratch_db()
    config = Config(db_dsn=_scratch_dsn())
    engine = connect(config.db_dsn)
    apply_migrations(engine, MIGRATIONS_DIR)
    apply_seeds(engine, SEEDS_DIR)
    engine.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING",
        (PROJECT, PROJECT),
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
        "worklog": 20, "artifacts": 6, "inbox": 2, "notices": 2,
    }
    assert report["workers"] == ["worker-synth-1", "worker-synth-2"]
    assert report["not_read"] == ["qa.md", "review.md", "worklog.md", "workers.md"]

    # The skipped task is the ambiguous one; nothing else was skipped.
    assert len(report["skipped"]) == 1
    assert report["skipped"][0]["task_id"] == UNKNOWN
    assert "ambiguous" in report["skipped"][0]["reason"]
    # The missing artifact and the unmatched file are listed, not silent.
    assert report["missing"] == [
        {"task_id": FEATURE, "artifact": "brief-impl.md", "phase": "charter"}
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
    findings = engine.fetchone(
        "SELECT findings FROM reviews WHERE task_id = %s AND phase = 'section-3-1'",
        (FEATURE,))["findings"]
    assert findings == [{"finding": "F1", "text": "the synthetic impl misses a null check",
                         "verdict": "FIX"}]
    assert _count(engine, "qa", REVIEW) == 1
    assert engine.fetchone(
        "SELECT status FROM qa WHERE task_id = %s", (REVIEW,))["status"] == "OPEN"

    # The receipt and the audit row are in the DB.
    receipt = engine.fetchone(
        "SELECT * FROM import_receipts WHERE project_id = %s", (PROJECT,))
    assert receipt is not None and receipt["status"] == "completed"
    assert receipt["counts"]["tasks"] == 3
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

    plane = declare_role(engine, "plane", pid=92000, harness="test")["agent_id"]
    reviewer = declare_role(engine, "worker", pid=92001, harness="test",
                            task_id=BUGFIX)["agent_id"]

    # The bugfix at impl cannot leave impl yet: the §3.1 review has not
    # passed. The gate refuses (fail-closed on imported state).
    with pytest.raises(ValueError, match="no PASS review"):
        transition(engine, BUGFIX, "section-3-1", agent_id=plane)
    # The §3.1 review passes through the production tools; then it moves.
    slot = request_review(engine, BUGFIX, "section-3-1", reviewer=reviewer, agent_id=plane)
    recorded = record_review(engine, slot["review_id"], "PASS",
                             [{"finding": "F1", "verdict": "FIX"}], agent_id=reviewer)
    assert recorded["verdict"] == "PASS"
    moved = transition(engine, BUGFIX, "section-3-1", agent_id=plane)
    assert moved["phase"] == "section-3-1" and moved["status"] == "IN_REVIEW"
    # The move released the imported EXECUTING claim for impl.
    assert engine.fetchone(
        "SELECT status FROM claims WHERE task_id = %s AND phase = 'impl'",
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
    venv_bin = APP_DIR.parent / ".venv" / "bin" / "workflow-app"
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
