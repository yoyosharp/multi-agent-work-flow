"""v7.0.4 fix round 3 tests: daemon log + `logs`, board chip filter /
phase cards, charter channel (item 6).

Needs a live Postgres for the DB tests; skipped when unreachable.
Scratch rows use the `test-fix3-` prefix and are deleted in finally
blocks.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import json
import logging
import threading
import time
from pathlib import Path

import pytest

from workflow_app.board import _task_detail_html, _task_list_html
from workflow_app.cli import build_parser, cmd_logs
from workflow_app.config import load_config
from workflow_app.daemon import Daemon, heartbeat_loop
from workflow_app.daemon_log import (
    daemon_log_path,
    follow_log,
    read_log_tail,
    setup_daemon_log,
)
from workflow_app.db import connect, now_epoch

PROJECT = "test-fix3-project"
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
        """INSERT INTO projects (project_id, name) VALUES (%s, %s)
           ON CONFLICT (project_id) DO NOTHING""",
        (PROJECT, PROJECT),
    )
    yield eng
    eng.close()


def _insert_task(engine, task_id: str, phase: str = "charter",
                 status: str = "PLANNED", idle_days: float = 0) -> None:
    last_action = now_epoch() - int(idle_days * 86400)
    engine.execute(
        """INSERT INTO tasks (task_id, project_id, form_id, form_version,
                              status, phase, goal, last_action_at)
           VALUES (%s, %s, 'feature', 0, %s, %s, 'fix3 goal', %s)
           ON CONFLICT (task_id) DO UPDATE SET phase = EXCLUDED.phase,
               status = EXCLUDED.status, last_action_at = EXCLUDED.last_action_at""",
        (task_id, PROJECT, status, phase, last_action),
    )


def _cleanup(engine, task_id: str) -> None:
    for table in ("claims", "decisions", "reviews", "worklog", "artifacts",
                  "qa", "inbox", "notices"):
        engine.execute(f"DELETE FROM {table} WHERE task_id = %s", (task_id,))
    engine.execute("DELETE FROM tasks WHERE task_id = %s", (task_id,))


# --- 1. daemon log + logs command -------------------------------------------


def test_daemon_log_tail_and_follow(tmp_path):
    logger, path = setup_daemon_log(tmp_path)
    assert path == daemon_log_path(tmp_path)
    logger.info("boot line")
    for handler in logger.handlers:
        handler.flush()
    assert any("boot line" in line for line in read_log_tail(path, 10))
    assert read_log_tail(path, 0) == []

    # Follow: a line appended after follow starts is emitted; the
    # bounded idle-poll exit keeps the test finite.
    emitted: list[str] = []
    writer = threading.Timer(
        0.2, lambda: path.open("a", encoding="utf-8").write("streamed line\n"))
    writer.start()
    follow_log(path, emitted.append, poll_seconds=0.05, max_idle_polls=10)
    writer.join()
    assert emitted == ["streamed line"]

    with pytest.raises(FileNotFoundError):
        follow_log(tmp_path / "absent.log", emitted.append)


def test_logs_command_absent_and_tail(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("WORKFLOW_RUN_DIR", str(tmp_path))
    args = argparse.Namespace(follow=False, lines=100)
    assert cmd_logs(args) == 1
    assert "no daemon log" in capsys.readouterr().err

    logger, path = setup_daemon_log(tmp_path)
    for i in range(5):
        logger.info("line %d", i)
    for handler in logger.handlers:
        handler.flush()
    assert cmd_logs(argparse.Namespace(follow=False, lines=2)) == 0
    out = capsys.readouterr().out
    assert "line 4" in out and "line 3" in out and "line 0" not in out

    # Parser shape: full explicit flags, no short flags.
    parsed = build_parser().parse_args(["logs", "--follow", "--lines", "7"])
    assert parsed.follow is True and parsed.lines == 7


@requires_db
def test_daemon_boot_and_heartbeat_write_log(engine, tmp_path):
    config = dataclasses.replace(load_config(), run_dir=str(tmp_path))
    daemon = Daemon(config)
    daemon.start()
    try:
        text = daemon.log_path.read_text(encoding="utf-8")
        assert "daemon boot:" in text and "migrations applied:" in text

        # One heartbeat cycle parks an idle task and logs it.
        task_id = "test-fix3-stale"
        _insert_task(engine, task_id, status="IN_PROGRESS", idle_days=10)
        try:
            stop = threading.Event()
            thread = threading.Thread(
                target=heartbeat_loop,
                args=(lambda: connect(config.db_dsn), config.harness,
                      str(tmp_path / "spawns"), 0.05, stop, None),
                kwargs={"logger": daemon.logger},
                daemon=True,
            )
            thread.start()
            deadline = time.time() + 10
            while time.time() < deadline:
                row = engine.fetchone(
                    "SELECT status FROM tasks WHERE task_id = %s", (task_id,))
                if row and row["status"] == "ON_STALE":
                    break
                time.sleep(0.1)
            stop.set()
            thread.join(timeout=5)
            assert row["status"] == "ON_STALE"
            for handler in daemon.logger.handlers:
                handler.flush()
            text = daemon.log_path.read_text(encoding="utf-8")
            assert f"task parked ON_STALE: {task_id}" in text
        finally:
            _cleanup(engine, task_id)
    finally:
        daemon.stop()
    text = daemon.log_path.read_text(encoding="utf-8")
    assert "daemon stopped cleanly" in text


# --- 2. board: chip filter, grid, phase cards --------------------------------


@requires_db
def test_board_chip_filter_counts_and_pagination(engine):
    ids = ["test-fix3-chip-a", "test-fix3-chip-b", "test-fix3-chip-c"]
    try:
        _insert_task(engine, ids[0], status="PLANNED")
        _insert_task(engine, ids[1], status="IN_PROGRESS")
        _insert_task(engine, ids[2], status="DELIVERED")
        html = _task_list_html(engine, {"project_id": [PROJECT]})
        # Chips with counts, default set on, DELIVERED off, no multi-select.
        assert "multiple" not in html
        assert 'class="chip chip-on"' in html and 'class="chip"' in html
        assert 'chip-count">1<' in html
        assert ids[0] in html and ids[1] in html and ids[2] not in html
        # Status pills + footer counts + dropdowns from actual values.
        assert "pill pill-planned" in html and "pill pill-in-progress" in html
        assert "footer-counts" in html and "DELIVERED <strong>1</strong>" in html
        assert '<select name="form_id">' in html
        assert '<select name="project_id">' in html
        assert PROJECT in html and "Clear filter" in html
        # Expandable phase rows.
        assert "row-toggle" in html and "mini-phase" in html
        # Pagination preserves the filter.
        html_page = _task_list_html(engine, {
            "project_id": [PROJECT], "status": ["PLANNED", "IN_PROGRESS"],
            "per_page": ["1"],
        })
        assert "Next page" in html_page
        assert "status=PLANNED" in html_page and "status=IN_PROGRESS" in html_page
        assert f"project_id={PROJECT}" in html_page and "page=2" in html_page
        # Explicit empty set + search.
        html_none = _task_list_html(engine, {
            "project_id": [PROJECT], "status": ["NONE"]})
        assert "0 task(s)" in html_none  # ledger/summary sections are unfiltered by design
        html_search = _task_list_html(engine, {
            "project_id": [PROJECT], "q": ["chip-b"]})
        assert ids[1] in html_search and "1 task(s)" in html_search  # ids[0] appears only in the form-migration warning (v0 task, v1 latest)
    finally:
        for task_id in ids:
            _cleanup(engine, task_id)


@requires_db
def test_board_phase_cards_and_modal(engine):
    task_id = "test-fix3-cards"
    try:
        _insert_task(engine, task_id, phase="plan", status="IN_PROGRESS")
        artifact = engine.fetchone(
            """INSERT INTO artifacts (task_id, name, phase, kind, content_ref, created_at)
               VALUES (%s, 'brief-impl.md', 'charter', 'brief', 'brief-impl.md', %s)
               RETURNING artifact_id""",
            (task_id, now_epoch()),
        )
        engine.execute(
            """INSERT INTO claims (task_id, worker_id, phase, status, reason, created_at)
               VALUES (%s, 'claude:4242', 'plan', 'EXECUTING', 'planning', %s)""",
            (task_id, now_epoch()),
        )
        engine.execute(
            """INSERT INTO decisions (task_id, gate, verdict, decided_by, status, created_at)
               VALUES (%s, 'charter-gate', 'GO', 'human', 'RELEASED', %s)""",
            (task_id, now_epoch()),
        )
        engine.execute(
            """INSERT INTO reviews (task_id, phase, reviewer, verdict, findings, created_at)
               VALUES (%s, 'plan', 'claude:99', 'PASS', '[]', %s)""",
            (task_id, now_epoch()),
        )
        engine.execute(
            """INSERT INTO worklog (task_id, agent_id, entry, created_at)
               VALUES (%s, 'claude:4242', 'plan phase started', %s)""",
            (task_id, now_epoch()),
        )
        status, html = _task_detail_html(engine, task_id)
        assert status == 200
        # Cards: completed / current / upcoming, gate badge, claim, counts.
        assert "phase-cards" in html and "phase-card phase-done" in html
        assert "phase-card phase-current" in html
        assert "phase-card phase-upcoming" in html
        assert "gate-badge" in html and "charter-gate" in html
        assert "claude:4242" in html and "artifacts 1/2" in html
        # Modal: submitted + missing artifacts, click-through, decisions,
        # reviews, claim history, worklog.
        assert 'class="phase-modal"' in html
        assert "Required artifacts" in html and "brief-impl-scope.md" in html and "TO FILL" in html
        assert f"/tasks/{task_id}/artifacts/{artifact['artifact_id']}" in html
        assert "Gate decisions" in html and "GO" in html
        assert "Claim history" in html and "planning" in html
        assert "plan phase started" in html
    finally:
        _cleanup(engine, task_id)


# --- 3. charter channel -------------------------------------------------------


def test_charter_channel_text_everywhere():
    seed = json.loads((APP_DIR / "seeds" / "agent_roles.json").read_text())
    plane = next(r for r in seed["agent_roles"] if r["name"] == "plane")
    assert "charter rides in task.goal" in plane["template"]
    assert "Intake + charter are plane-owned" in plane["template"]
    assert "plane-actor phases only" in plane["template"]
    assert "brief-impl.md" in plane["template"]

    up = (APP_DIR / "migrations" / "0018_charter_channel_template.up.sql").read_text()
    down = (APP_DIR / "migrations" / "0018_charter_channel_template.down.sql").read_text()
    assert "charter rides in task.goal" in up
    assert "charter rides in task.goal" not in down

    boot = (APP_DIR / "bootstrap" / "commands" / "control-plane.md").read_text()
    assert "charter rides in `task.goal`" in boot
    assert "plane-owned" in boot


@requires_db
def test_charter_tool_descriptions_and_list_goal(engine):
    from workflow_app.mcp_server import build_server

    server = build_server()

    async def run() -> None:
        from mcp.client import Client

        async with Client(server) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert len(tools) == 37  # get_artifact added
            assert "pending_area" in tools
            for name in ("create_task", "update_task"):
                description = tools[name].description or ""
                assert "charter rides in goal" in description, name
                assert "list of charter lines" in description, name
            task_id = "test-fix3-charter"
            _cleanup(engine, task_id)
            try:
                result = await client.call_tool("create_task", {
                    "form_id": "feature",
                    "goal": ["Goal: ship it", "Scope: backend only",
                             "Criteria: tests pass"],
                    "project_id": PROJECT,
                    "task_id": task_id,
                })
                assert not result.is_error, result.content
                row = engine.fetchone(
                    "SELECT goal FROM tasks WHERE task_id = %s", (task_id,))
                assert "Goal: ship it" in row["goal"]
            finally:
                _cleanup(engine, task_id)

    asyncio.run(run())
