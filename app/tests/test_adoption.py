"""Adoption tests: the .env config file, install (replaces init, user
decision 2026-12-09 — REPLACE), and the board settings MCP install.

Needs a live Postgres (the local dev cluster, database `workflow`) for
the install and board tests. Skipped when the DB is unreachable — but the
adoption flow is only verified when they run. Scratch rows use ids
prefixed `test-adoption-` and are deleted in finally blocks.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

import workflow_app.cli as cli_mod
import workflow_app.config as config_mod
from workflow_app.board import BoardHandler
from workflow_app.cli import SAMPLE_PROJECT_ID, SAMPLE_PROJECT_NAME, cmd_install
from workflow_app.config import Config, load_config, load_dotenv, write_dotenv_values
from workflow_app.db import connect

APP_DIR = Path(__file__).resolve().parent.parent
VENV_BIN = APP_DIR / ".venv" / "bin" / "workflow-app"
BOARD_PORT = 18793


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


# --- .env ---------------------------------------------------------------

def test_dotenv_parsing_and_scope(tmp_path: Path, monkeypatch) -> None:
    """Only WORKFLOW_* keys are read, only when not already set; quotes,
    export prefix, comments, and junk lines are handled."""
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "# a comment\n"
        "WORKFLOW_DB_DSN=postgresql://workflow@localhost:5432/workflow\n"
        "export WORKFLOW_BOARD_PORT='8799'\n"
        'WORKFLOW_MCP_PORT="8798"\n'
        "PATH=/should/not/be/read\n"
        "NOEQUALS\n"
        "\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("WORKFLOW_BOARD_PORT", raising=False)
    monkeypatch.delenv("WORKFLOW_MCP_PORT", raising=False)
    monkeypatch.delenv("WORKFLOW_DB_DSN", raising=False)
    try:
        applied = load_dotenv(dotenv)
        assert applied["WORKFLOW_DB_DSN"] == "postgresql://workflow@localhost:5432/workflow"
        assert applied["WORKFLOW_BOARD_PORT"] == "8799"
        assert applied["WORKFLOW_MCP_PORT"] == "8798"
        assert "PATH" not in applied
        assert os.environ["PATH"] != "/should/not/be/read"
    finally:
        for key in ("WORKFLOW_DB_DSN", "WORKFLOW_BOARD_PORT", "WORKFLOW_MCP_PORT"):
            os.environ.pop(key, None)


def test_dotenv_missing_file_is_a_noop(tmp_path: Path) -> None:
    assert load_dotenv(tmp_path / "no-such.env") == {}


def test_dotenv_env_var_wins(tmp_path: Path, monkeypatch) -> None:
    """An environment variable set in the shell wins over the .env file."""
    dotenv = tmp_path / ".env"
    dotenv.write_text("WORKFLOW_DB_DSN=postgresql://from-dotenv@localhost:5432/workflow\n",
                      encoding="utf-8")
    monkeypatch.setenv("WORKFLOW_DB_DSN", "postgresql://from-shell@localhost:5432/workflow")
    applied = load_dotenv(dotenv)
    assert "WORKFLOW_DB_DSN" not in applied
    assert os.environ["WORKFLOW_DB_DSN"] == "postgresql://from-shell@localhost:5432/workflow"


def test_load_config_reads_dotenv(tmp_path: Path, monkeypatch) -> None:
    """load_config() picks the DSN up from the app .env file (the dev DSN
    is used so a leak would still be harmless)."""
    dotenv = tmp_path / ".env"
    dotenv.write_text("WORKFLOW_DB_DSN=postgresql://workflow@localhost:5432/workflow\n",
                      encoding="utf-8")
    monkeypatch.delenv("WORKFLOW_DB_DSN", raising=False)
    monkeypatch.setattr(config_mod, "DOTENV_PATH", dotenv)
    try:
        assert load_config().db_dsn == "postgresql://workflow@localhost:5432/workflow"
    finally:
        os.environ.pop("WORKFLOW_DB_DSN", None)


# --- write_dotenv_values -----------------------------------------------

def test_write_dotenv_values_appends_replaces_and_preserves(tmp_path: Path) -> None:
    """A new key is appended, an existing key is replaced in place, and
    comments and other keys are kept verbatim."""
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "# a comment\n"
        "WORKFLOW_DB_DSN=postgresql://old@localhost:5432/workflow\n"
        "OTHER=keep-me\n",
        encoding="utf-8",
    )
    written = write_dotenv_values(
        dotenv,
        {
            "WORKFLOW_DB_DSN": "postgresql://new@localhost:5432/workflow",
            "WORKFLOW_BOARD_PORT": "8799",
        },
    )
    assert written == ["WORKFLOW_DB_DSN", "WORKFLOW_BOARD_PORT"]
    assert dotenv.read_text(encoding="utf-8") == (
        "# a comment\n"
        "WORKFLOW_DB_DSN=postgresql://new@localhost:5432/workflow\n"
        "OTHER=keep-me\n"
        "WORKFLOW_BOARD_PORT=8799\n"
    )


def test_write_dotenv_values_creates_file(tmp_path: Path) -> None:
    dotenv = tmp_path / "sub" / ".env"
    write_dotenv_values(dotenv, {"WORKFLOW_DB_DSN": "postgresql://x@localhost:5432/workflow"})
    assert dotenv.read_text(encoding="utf-8") == (
        "WORKFLOW_DB_DSN=postgresql://x@localhost:5432/workflow\n"
    )


def test_write_dotenv_values_rejects_non_workflow_keys(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="only WORKFLOW_"):
        write_dotenv_values(tmp_path / ".env", {"PATH": "/nope"})


# --- install (the setup command; init registers projects) ---------------

@requires_db
def test_install_env_writes_dotenv_seeds_registers_and_creates_sample(tmp_path: Path, monkeypatch) -> None:
    """install --env writes the DSN into the .env file and uses it for the
    run, then updates (applies the migrations), seeds, registers the node,
    creates the fixed sample project — and installs no bootstrap anywhere
    (MCP registration is a board Settings action now; registering a real
    project is `init`'s job, alongside install)."""
    home = tmp_path / "home"
    run_dir = tmp_path / "run"
    dotenv = tmp_path / ".env"
    home.mkdir()
    run_dir.mkdir()
    monkeypatch.setenv("HOME", str(home))
    # Point the install subprocess at the same DB this test reads: the
    # selftest run uses a scratch DSN, and the default would be the dev DB.
    dsn = load_config().db_dsn
    env = dict(
        os.environ,
        HOME=str(home),
        WORKFLOW_RUN_DIR=str(run_dir),
        WORKFLOW_DOTENV_PATH=str(dotenv),
        WORKFLOW_DB_DSN=dsn,
    )
    node_id = None
    try:
        r = subprocess.run(
            [str(VENV_BIN), "install", "--env", f"WORKFLOW_DB_DSN={dsn}"],
            capture_output=True, text=True, timeout=120, env=env,
        )
        assert r.returncode == 0, r.stdout + r.stderr
        assert "install: connected" in r.stdout, r.stdout
        assert f"sample project: {SAMPLE_PROJECT_ID}" in r.stdout, r.stdout
        # --env wrote the DSN into the .env file.
        assert dotenv.is_file()
        assert f"WORKFLOW_DB_DSN={dsn}" in dotenv.read_text(encoding="utf-8")
        # No bootstrap anywhere: install never registers the MCP server.
        assert not (home / ".claude").exists()
        assert not (home / ".codex").exists()
        assert not (run_dir / "boot-instruction.md").exists()
        engine = connect(dsn)
        try:
            node_id = (run_dir / "node_id").read_text(encoding="utf-8").strip()
            receipt = engine.fetchone(
                "SELECT node_id, harness FROM init_receipts WHERE node_id = %s", (node_id,)
            )
            assert receipt is not None and receipt["harness"] == "codex"
            project = engine.fetchone(
                "SELECT project_id, name, repo FROM projects WHERE project_id = %s",
                (SAMPLE_PROJECT_ID,),
            )
            assert project is not None
            assert project["name"] == SAMPLE_PROJECT_NAME
            assert project["repo"] is None
            global_rows = engine.fetchone(
                "SELECT count(*) AS n FROM config WHERE scope = 'global'"
            )["n"]
            sample_rows = engine.fetchone(
                "SELECT count(*) AS n FROM config WHERE scope = 'project' AND project_id = %s",
                (SAMPLE_PROJECT_ID,),
            )["n"]
            assert sample_rows == global_rows
        finally:
            engine.execute(
                "DELETE FROM config WHERE project_id = %s AND scope = 'project'",
                (SAMPLE_PROJECT_ID,),
            )
            engine.execute("DELETE FROM projects WHERE project_id = %s", (SAMPLE_PROJECT_ID,))
            if node_id is not None:
                engine.execute("DELETE FROM init_receipts WHERE node_id = %s", (node_id,))
            engine.close()
    finally:
        # Belt-and-braces: the sample project id is fixed, so a leftover
        # from an interrupted run must not pollute the DB.
        engine = connect(dsn)
        try:
            engine.execute(
                "DELETE FROM config WHERE project_id = %s AND scope = 'project'",
                (SAMPLE_PROJECT_ID,),
            )
            engine.execute("DELETE FROM projects WHERE project_id = %s", (SAMPLE_PROJECT_ID,))
        finally:
            engine.close()
    # `init` is back (the project-registration command, alongside
    # install): the parser accepts it with --name/--location/--harness,
    # and `install --help` shows --env but none of init's flags.
    r = subprocess.run([str(VENV_BIN), "init", "--help"],
                       capture_output=True, text=True, timeout=30, env=env)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "--name" in r.stdout and "--location" in r.stdout and "--harness" in r.stdout
    r = subprocess.run([str(VENV_BIN), "install", "--help"],
                       capture_output=True, text=True, timeout=30, env=env)
    assert "--env" in r.stdout
    assert "--harness" not in r.stdout
    assert "--no-bootstrap" not in r.stdout
    assert "--project-id" not in r.stdout
    assert "--repo" not in r.stdout


@requires_db
def test_install_eval_gate_blocks_registration(tmp_path: Path, monkeypatch) -> None:
    """A failing eval blocks the install: exit 1 and no node is
    registered. (The gate path, with a stubbed eval — a failing scenario
    would need corrupting the seeds.)"""
    run_dir = tmp_path / "run"
    dotenv = tmp_path / ".env"
    run_dir.mkdir()
    monkeypatch.setenv("WORKFLOW_RUN_DIR", str(run_dir))
    monkeypatch.setenv("WORKFLOW_DOTENV_PATH", str(dotenv))
    monkeypatch.setenv("WORKFLOW_DB_DSN", load_config().db_dsn)
    monkeypatch.setattr(
        cli_mod, "_eval_or_fail",
        lambda engine, config: {"failed": 1, "scenarios": 13, "passed": 12},
    )
    node_id = "test-install-gate-node"
    rc = cmd_install(argparse.Namespace(env=None, node_id=node_id))
    assert rc == 1
    engine = connect(load_config().db_dsn)
    try:
        assert engine.fetchone(
            "SELECT 1 AS ok FROM init_receipts WHERE node_id = %s", (node_id,)
        ) is None
    finally:
        engine.close()


# --- board settings: the MCP install ------------------------------------

@requires_db
def test_board_settings_mcp_install(tmp_path: Path, monkeypatch) -> None:
    """The settings page lists the project and the two harnesses; Install
    splits in two — the MCP server is registered GLOBALLY (in the
    harness's global config under HOME), and the hooks/guard are installed
    project-scoped into the repo dir. It refuses unknown harnesses,
    unknown projects, and projects with no repo dir."""
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    monkeypatch.setenv("HOME", str(home))
    engine = connect(load_config().db_dsn)
    cfg = Config(board_port=BOARD_PORT, db_dsn=load_config().db_dsn)
    BoardHandler.config = cfg
    server = ThreadingHTTPServer(("127.0.0.1", BOARD_PORT), BoardHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    try:
        engine.execute(
            "INSERT INTO projects (project_id, name, repo) VALUES (%s, %s, %s)",
            ("test-adoption-settings", "Adoption settings", str(repo)),
        )
        engine.execute(
            "INSERT INTO projects (project_id, name, repo) VALUES (%s, %s, %s)",
            ("test-adoption-norepo", "No repo", None),
        )
        thread.start()

        def get(path: str) -> str:
            with urllib.request.urlopen(f"http://127.0.0.1:{BOARD_PORT}{path}", timeout=10) as resp:
                return resp.read().decode("utf-8")

        def post(path: str, fields: dict[str, str]) -> tuple[int, str]:
            data = urllib.parse.urlencode(fields).encode("utf-8")
            request = urllib.request.Request(
                f"http://127.0.0.1:{BOARD_PORT}{path}", data=data, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=10) as resp:
                    return resp.status, resp.read().decode("utf-8")
            except urllib.error.HTTPError as exc:
                return exc.code, exc.read().decode("utf-8")

        settings = get("/settings")
        assert "test-adoption-settings" in settings
        assert str(repo) in settings  # the install target is shown
        assert "Claude Code" in settings and "Codex" in settings
        assert 'href="/settings"' in get("/")  # the left menu bar links here
        # Claude install: the MCP registration is global, the hooks are
        # project-scoped. No .mcp.json in the repo.
        status, body = post("/settings/mcp-install",
                            {"project_id": "test-adoption-settings", "harness": "claude"})
        assert status == 200, body
        assert json.loads((home / ".claude.json").read_text(encoding="utf-8"))[
            "mcpServers"]["workflow"]["command"] == "workflow-app"
        assert not (repo / ".mcp.json").exists()
        assert (repo / ".claude" / "settings.json").is_file()
        assert (repo / ".claude" / "hooks" / "domain-guard.sh").is_file()
        assert (repo / ".claude" / "hooks" / "wake-gate.sh").is_file()
        assert not (home / ".claude").exists()
        # Codex install: same split — global MCP, project-scoped hooks.
        status, body = post("/settings/mcp-install",
                            {"project_id": "test-adoption-settings", "harness": "codex"})
        assert status == 200, body
        assert "[mcp_servers.workflow]" in (home / ".codex" / "config.toml").read_text(encoding="utf-8")
        assert "[mcp_servers.workflow]" not in (repo / ".codex" / "config.toml").read_text(encoding="utf-8")
        assert (repo / ".codex" / "hooks.json").is_file()
        assert (repo / ".codex" / "hooks" / "domain-guard.sh").is_file()
        assert not (home / ".codex" / "hooks").exists()
        # Refusals.
        status, _ = post("/settings/mcp-install",
                         {"project_id": "test-adoption-settings", "harness": "gemini"})
        assert status == 400
        status, _ = post("/settings/mcp-install",
                         {"project_id": "test-adoption-nope", "harness": "claude"})
        assert status == 400
        status, body = post("/settings/mcp-install",
                            {"project_id": "test-adoption-norepo", "harness": "claude"})
        assert status == 400 and "no repo directory" in body
    finally:
        server.shutdown()
        server.server_close()
        engine.execute(
            "DELETE FROM config WHERE project_id LIKE 'test-adoption-%' AND scope = 'project'"
        )
        engine.execute("DELETE FROM projects WHERE project_id LIKE 'test-adoption-%'")
        engine.close()
