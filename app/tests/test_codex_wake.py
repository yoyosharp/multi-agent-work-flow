"""Codex queue wake tests (2026-12-22).

Heartbeat job 2 queues a wake into live Codex sessions with pending
work. Subprocess is always mocked — no real `codex queue` call.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from workflow_app.codex_wake import MAX_QUEUE_FAILURES, WAKE_MESSAGE, queue_codex_wakes
from workflow_app.config import load_config
from workflow_app.db import connect, now_epoch
from workflow_app.roles import declare_role, register_agent

PROJECT = "test-codex-wake-project"
NODE = "test-codex-wake-node"
APP_DIR = Path(__file__).resolve().parents[1]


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


@pytest.fixture()
def engine():
    eng = connect(load_config().db_dsn)
    eng.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING", (PROJECT, PROJECT))
    eng.execute(
        "INSERT INTO nodes (node_id, created_at) VALUES (%s, %s) "
        "ON CONFLICT (node_id) DO NOTHING", (NODE, now_epoch()))
    eng.execute("UPDATE nodes SET paused = false WHERE node_id = %s", (NODE,))
    yield eng
    eng.execute("DELETE FROM notices WHERE recipient_role = 'worker' "
                "AND body::text LIKE '%codex-wake-test%'")
    eng.execute("DELETE FROM agents WHERE agent_id LIKE 'codex:9900%' "
                "OR agent_id LIKE 'claude:9900%'")
    eng.execute("UPDATE nodes SET paused = false WHERE node_id = %s", (NODE,))
    eng.close()


class FakeRunner:
    def __init__(self, returncode: int = 0):
        self.calls: list[list[str]] = []
        self.returncode = returncode

    def __call__(self, argv):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, self.returncode, "", "boom")


def _declare(engine, pid=990001, harness="codex", session_id="sess-1",
             task_id=None):
    return declare_role(engine, "worker", pid=pid, harness=harness,
                        node_id=NODE, project_id=PROJECT,
                        session_id=session_id, task_id=task_id)


def _notice(engine, notice_type="review_requested"):
    engine.execute(
        "INSERT INTO notices (task_id, recipient_role, notice_type, body, "
        "is_pending, created_at) VALUES (NULL, 'worker', %s, "
        "'{\"mark\": \"codex-wake-test\"}'::jsonb, true, %s)",
        (notice_type, now_epoch()))


def _task(engine, suffix):
    task_id = f"test-codex-wake-task-{suffix}"
    engine.execute(
        """INSERT INTO tasks (task_id, project_id, form_id, form_version,
                              status, phase, goal)
           SELECT %s, %s, form_id, form_version, 'IN_PROGRESS', 'impl',
                  'codex-wake-test'
           FROM forms ORDER BY form_version DESC, form_id LIMIT 1
           ON CONFLICT (task_id) DO NOTHING""",
        (task_id, PROJECT),
    )
    return task_id


def _claim(engine, task_id, worker_id):
    engine.execute(
        """INSERT INTO claims (task_id, worker_id, phase, resource_tokens,
                               status, reason)
           VALUES (%s, %s, 'impl', '[]'::jsonb, 'EXECUTING',
                   'codex-wake-test')""",
        (task_id, worker_id),
    )


@requires_db
def test_queue_once_per_signature_no_time_requeue(engine):
    row = _declare(engine)
    assert row["session_id"] == "sess-1"
    _notice(engine)
    _notice(engine)
    runner = FakeRunner()
    now = now_epoch()
    results = queue_codex_wakes(engine, NODE, runner=runner, now=now)
    assert [r["queued"] for r in results] == [True]
    assert runner.calls[0][1:] == ["queue", "--thread", "sess-1",
                                    "--message", WAKE_MESSAGE]
    # Same signature: never re-queued, however much time passes.
    assert queue_codex_wakes(engine, NODE, runner=runner, now=now + 60) == []
    # Pin heartbeat far future so simulated times stay "live".
    engine.execute("UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
                   (now + 200000, row["agent_id"]))
    assert queue_codex_wakes(engine, NODE, runner=runner,
                             now=now + 86400) == []
    assert len(runner.calls) == 1
    # Acking pending work is consumption, not new work: no requeue.
    engine.execute(
        "UPDATE notices SET is_pending = false WHERE notice_id = "
        "(SELECT MAX(notice_id) FROM notices "
        " WHERE body::text LIKE '%codex-wake-test%')")
    assert queue_codex_wakes(engine, NODE, runner=runner,
                             now=now + 86401) == []
    engine.execute("UPDATE notices SET is_pending = false "
                   "WHERE body::text LIKE '%codex-wake-test%'")
    assert queue_codex_wakes(engine, NODE, runner=runner,
                             now=now + 86402) == []
    # New pending row: high-water mark changes and queues again.
    _notice(engine)
    results = queue_codex_wakes(engine, NODE, runner=runner, now=now + 90001)
    assert [r["queued"] for r in results] == [True]
    assert len(runner.calls) == 2


@requires_db
def test_no_queue_cases(engine):
    runner = FakeRunner()
    now = now_epoch()
    # Claude agent: no queue.
    _declare(engine, pid=990002, harness="claude", session_id="sess-c")
    _notice(engine)
    assert queue_codex_wakes(engine, NODE, runner=runner, now=now) == []
    # Codex agent without session_id: no queue, no error.
    _declare(engine, pid=990003, session_id=None)
    assert queue_codex_wakes(engine, NODE, runner=runner, now=now) == []
    assert runner.calls == []


@requires_db
def test_executing_claim_wake_is_scoped_to_the_worker(engine):
    task_id = _task(engine, "claim-scope")
    try:
        row = _declare(engine, pid=990008, session_id="sess-scope",
                       task_id=task_id)
        runner = FakeRunner()
        now = now_epoch()
        # Another worker's EXECUTING claim on the same task is not this
        # worker's wake signal.
        _claim(engine, task_id, "codex:other-worker")
        assert queue_codex_wakes(engine, NODE, runner=runner, now=now) == []
        # This worker's own EXECUTING claim wakes it once.
        _claim(engine, task_id, row["agent_id"])
        results = queue_codex_wakes(engine, NODE, runner=runner, now=now + 1)
        assert [r["queued"] for r in results] == [True]
        assert queue_codex_wakes(engine, NODE, runner=runner,
                                 now=now + 2) == []
    finally:
        engine.execute("DELETE FROM claims WHERE task_id = %s", (task_id,))
        engine.execute("DELETE FROM agents WHERE task_id = %s", (task_id,))
        engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


@requires_db
def test_spawn_notice_never_triggers(engine):
    _declare(engine, pid=990004, session_id="sess-spawn")
    _notice(engine, notice_type="spawn")
    runner = FakeRunner()
    assert queue_codex_wakes(engine, NODE, runner=runner,
                             now=now_epoch()) == []
    assert runner.calls == []


@requires_db
def test_held_on_paused_node_not_queued_resume_queues(engine):
    row = _declare(engine, pid=990005, session_id="sess-pause")
    _notice(engine)
    runner = FakeRunner()
    now = now_epoch()
    engine.execute("UPDATE nodes SET paused = true WHERE node_id = %s", (NODE,))
    engine.execute("UPDATE agents SET held_at = %s WHERE agent_id = %s",
                   (now, row["agent_id"]))
    assert queue_codex_wakes(engine, NODE, runner=runner, now=now) == []
    # Resume: held report stands, node unpaused -> queue.
    engine.execute("UPDATE nodes SET paused = false WHERE node_id = %s", (NODE,))
    results = queue_codex_wakes(engine, NODE, runner=runner, now=now)
    assert [r["queued"] for r in results] == [True]


@requires_db
def test_queue_failure_retries_next_heartbeat_capped(engine):
    row = _declare(engine, pid=990006, session_id="sess-fail")
    _notice(engine)
    runner = FakeRunner(returncode=1)
    now = now_epoch()
    # Failure is not delivery: retry every heartbeat, no time gate.
    for i in range(MAX_QUEUE_FAILURES):
        results = queue_codex_wakes(engine, NODE, runner=runner, now=now + i)
        assert results[0]["queued"] is False
        assert "exited 1" in results[0]["error"]
    assert len(runner.calls) == MAX_QUEUE_FAILURES
    # Cap reached for this signature: stop, even much later.
    # Pin heartbeat far future so simulated times stay "live".
    engine.execute("UPDATE agents SET last_heartbeat = %s WHERE agent_id = %s",
                   (now + 200000, row["agent_id"]))
    assert queue_codex_wakes(engine, NODE, runner=runner,
                             now=now + 86400) == []
    assert len(runner.calls) == MAX_QUEUE_FAILURES
    # Signature change re-arms; success then stops retries.
    _notice(engine)
    runner.returncode = 0
    results = queue_codex_wakes(engine, NODE, runner=runner, now=now + 86401)
    assert [r["queued"] for r in results] == [True]
    assert queue_codex_wakes(engine, NODE, runner=runner,
                             now=now + 90000) == []


@requires_db
def test_register_agent_captures_session_and_redeclare_keeps_it(engine):
    row = register_agent(engine, pid=990007, harness="codex", role="worker",
                         node_id=NODE, project_id=PROJECT,
                         session_id="sess-reg")
    assert row["session_id"] == "sess-reg"
    row = register_agent(engine, pid=990007, harness="codex", role="worker",
                         node_id=NODE, project_id=PROJECT)
    assert row["session_id"] == "sess-reg"  # COALESCE keeps prior value


def test_migration_0031_and_seeds_carry_wake():
    up = (APP_DIR / "migrations" / "0031_codex_queue_wake.up.sql").read_text()
    down = (APP_DIR / "migrations" / "0031_codex_queue_wake.down.sql").read_text()
    assert "ADD COLUMN IF NOT EXISTS session_id" in up
    assert "codex_queue_wake" in up and "codex_binary_path" in up
    assert "DROP COLUMN IF EXISTS session_id" in down
    seeds = (APP_DIR / "seeds" / "agent_roles.json").read_text()
    assert "CODEX_THREAD_ID" in seeds  # 0032 capture wording
    assert "when you know it" not in seeds
    up32 = (APP_DIR / "migrations" / "0032_codex_thread_id_capture.up.sql").read_text()
    assert "CODEX_THREAD_ID" in up32
    config_seeds = (APP_DIR / "seeds" / "config.json").read_text()
    assert "codex_queue_wake" in config_seeds


@requires_db
def test_config_values_are_parsed_from_json_text(engine):
    """Seeded config rows are JSON TEXT: '""' must mean empty (PATH lookup),
    not the two-character literal that broke codex queue with WinError 2."""
    from workflow_app.codex_wake import _codex_binary, _config_value, _enabled
    saved = engine.fetchone(
        "SELECT config_value FROM config WHERE scope = 'global' "
        "AND project_id IS NULL AND config_key = 'codex_binary_path'")
    if saved is None:
        engine.execute(
            "INSERT INTO config (config_key, scope, project_id, config_value, "
            "created_at, updated_at) VALUES ('codex_binary_path', 'global', "
            "NULL, %s, %s, %s)", ('""', now_epoch(), now_epoch()))
    else:
        engine.execute(
            "UPDATE config SET config_value = %s WHERE scope = 'global' "
            "AND project_id IS NULL AND config_key = 'codex_binary_path'",
            ('""',))
    try:
        assert _config_value(engine, "codex_binary_path") == ""
        assert _enabled(engine) is True
        assert _codex_binary(engine) != '""'
    finally:
        if saved is None:
            engine.execute(
                "DELETE FROM config WHERE scope = 'global' "
                "AND project_id IS NULL AND config_key = 'codex_binary_path'")
        else:
            engine.execute(
                "UPDATE config SET config_value = %s WHERE scope = 'global' "
                "AND project_id IS NULL AND config_key = 'codex_binary_path'",
                (saved["config_value"],))


@requires_db
def test_local_node_id_reads_install_file(engine, tmp_path):
    from workflow_app.mcp_server import _local_node_id
    assert _local_node_id(engine, str(tmp_path)) is None
    (tmp_path / "node_id").write_text("node-abc\n", encoding="utf-8")
    assert _local_node_id(engine, str(tmp_path)) is None  # not registered here
    engine.execute(
        "INSERT INTO nodes (node_id, created_at) VALUES ('node-abc', %s) "
        "ON CONFLICT (node_id) DO NOTHING", (now_epoch(),))
    try:
        assert _local_node_id(engine, str(tmp_path)) == "node-abc"
    finally:
        engine.execute("DELETE FROM nodes WHERE node_id = 'node-abc'")
