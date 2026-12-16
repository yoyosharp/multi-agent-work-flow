"""Adoption tests: the .env config file, install (replaces init, user
decision 2026-12-09 — REPLACE), and the board settings MCP registration
(global) and hook install (project-scoped) — two separate endpoints.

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
import sys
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
from workflow_app.static_manifest import app_binary_path

APP_DIR = Path(__file__).resolve().parent.parent
# The CLI binary lives next to the interpreter running the tests — derive
# it from sys.executable, not from a hardcoded venv path: the venv is at
# the repo root on the dev VM and at app/.venv on a README-layout install.
VENV_BIN = Path(app_binary_path())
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
    """Only WORKFLOW_* keys and the DB parts are read, only when not
    already set; quotes, export prefix, comments, and junk lines are
    handled."""
    dotenv = tmp_path / ".env"
    dotenv.write_text(
        "# a comment\n"
        "WORKFLOW_DB_DSN=postgresql://workflow@localhost:5432/workflow\n"
        "export WORKFLOW_BOARD_PORT='8799'\n"
        'WORKFLOW_MCP_PORT="8798"\n'
        "db_url=localhost:5432/workflow\n"
        "db_username=workflow\n"
        "PATH=/should/not/be/read\n"
        "NOEQUALS\n"
        "\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("WORKFLOW_BOARD_PORT", raising=False)
    monkeypatch.delenv("WORKFLOW_MCP_PORT", raising=False)
    monkeypatch.delenv("WORKFLOW_DB_DSN", raising=False)
    monkeypatch.delenv("db_url", raising=False)
    monkeypatch.delenv("db_username", raising=False)
    try:
        applied = load_dotenv(dotenv)
        assert applied["WORKFLOW_DB_DSN"] == "postgresql://workflow@localhost:5432/workflow"
        assert applied["WORKFLOW_BOARD_PORT"] == "8799"
        assert applied["WORKFLOW_MCP_PORT"] == "8798"
        assert applied["db_url"] == "localhost:5432/workflow"
        assert applied["db_username"] == "workflow"
        assert "PATH" not in applied
        assert os.environ["PATH"] != "/should/not/be/read"
    finally:
        for key in ("WORKFLOW_DB_DSN", "WORKFLOW_BOARD_PORT", "WORKFLOW_MCP_PORT",
                    "db_url", "db_username"):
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


def _dsn_test_env(tmp_path: Path, monkeypatch, text: str) -> Path:
    """A temp .env for the DSN tests: the DB-part keys and WORKFLOW_DB_DSN
    are cleared from the environment first, so nothing leaks in."""
    dotenv = tmp_path / ".env"
    dotenv.write_text(text, encoding="utf-8")
    for key in ("db_url", "db_username", "db_password", "WORKFLOW_DB_DSN",
                "WORKFLOW_DOTENV_PATH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(config_mod, "DOTENV_PATH", dotenv)
    return dotenv


def test_dsn_built_from_parts(tmp_path: Path, monkeypatch) -> None:
    """load_config() builds the DSN from the db_url / db_username /
    db_password parts (the primary way)."""
    _dsn_test_env(
        tmp_path, monkeypatch,
        "db_url=localhost:5432/workflow\n"
        "db_username=workflow\n"
        "db_password=s3cret\n",
    )
    try:
        assert load_config().db_dsn == "postgresql://workflow:s3cret@localhost:5432/workflow"
    finally:
        for key in ("db_url", "db_username", "db_password", "WORKFLOW_DB_DSN"):
            os.environ.pop(key, None)


def test_dsn_parts_password_is_quoted(tmp_path: Path, monkeypatch) -> None:
    """A password with DSN-special characters is percent-encoded."""
    _dsn_test_env(
        tmp_path, monkeypatch,
        "db_url=localhost:5432/workflow\n"
        "db_username=workflow\n"
        "db_password=p@ss:word/with?chars\n",
    )
    try:
        assert load_config().db_dsn == (
            "postgresql://workflow:p%40ss%3Aword%2Fwith%3Fchars@localhost:5432/workflow"
        )
    finally:
        for key in ("db_url", "db_username", "db_password", "WORKFLOW_DB_DSN"):
            os.environ.pop(key, None)


def test_dsn_parts_empty_password_omitted(tmp_path: Path, monkeypatch) -> None:
    """No db_password (trust auth) builds a DSN without a password part."""
    _dsn_test_env(
        tmp_path, monkeypatch,
        "db_url=localhost:5432/workflow\n"
        "db_username=workflow\n",
    )
    try:
        assert load_config().db_dsn == "postgresql://workflow@localhost:5432/workflow"
    finally:
        for key in ("db_url", "db_username", "db_password", "WORKFLOW_DB_DSN"):
            os.environ.pop(key, None)


def test_dsn_partial_parts_fail_closed(tmp_path: Path, monkeypatch) -> None:
    """Only one of db_url / db_username is a user error, not a silent
    fallback to the DSN."""
    _dsn_test_env(tmp_path, monkeypatch, "db_url=localhost:5432/workflow\n")
    try:
        with pytest.raises(ValueError, match="must be set together"):
            load_config()
    finally:
        for key in ("db_url", "db_username", "db_password", "WORKFLOW_DB_DSN"):
            os.environ.pop(key, None)


def test_dsn_fallback_when_no_parts(tmp_path: Path, monkeypatch) -> None:
    """WORKFLOW_DB_DSN is the fallback when the parts are absent, so
    existing .env files keep working."""
    _dsn_test_env(
        tmp_path, monkeypatch,
        "WORKFLOW_DB_DSN=postgresql://fallback@localhost:5432/workflow\n",
    )
    try:
        assert load_config().db_dsn == "postgresql://fallback@localhost:5432/workflow"
    finally:
        for key in ("db_url", "db_username", "db_password", "WORKFLOW_DB_DSN"):
            os.environ.pop(key, None)


def test_dsn_parts_win_over_fallback(tmp_path: Path, monkeypatch) -> None:
    """When the parts are set, they win over a WORKFLOW_DB_DSN in the
    same file."""
    _dsn_test_env(
        tmp_path, monkeypatch,
        "db_url=localhost:5432/workflow\n"
        "db_username=workflow\n"
        "db_password=s3cret\n"
        "WORKFLOW_DB_DSN=postgresql://fallback@localhost:5432/workflow\n",
    )
    try:
        assert load_config().db_dsn == "postgresql://workflow:s3cret@localhost:5432/workflow"
    finally:
        for key in ("db_url", "db_username", "db_password", "WORKFLOW_DB_DSN"):
            os.environ.pop(key, None)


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


def test_write_dotenv_values_accepts_db_parts(tmp_path: Path) -> None:
    """write_dotenv_values accepts the DB parts (and still rejects
    unrelated keys)."""
    dotenv = tmp_path / ".env"
    written = write_dotenv_values(
        dotenv,
        {"db_url": "localhost:5432/workflow", "db_username": "workflow", "db_password": "x"},
    )
    assert written == ["db_url", "db_username", "db_password"]
    assert dotenv.read_text(encoding="utf-8") == (
        "db_url=localhost:5432/workflow\n"
        "db_username=workflow\n"
        "db_password=x\n"
    )
    with pytest.raises(ValueError, match="only WORKFLOW_"):
        write_dotenv_values(dotenv, {"PATH": "/nope"})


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
                """SELECT p.project_id, p.name, l.repo FROM projects p
                   LEFT JOIN project_locations l ON l.project_id = p.project_id
                   WHERE p.project_id = %s""",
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


# --- board settings: MCP registration (global) and hook install (project-scoped)

def _start_board() -> tuple[ThreadingHTTPServer, threading.Thread]:
    loaded = load_config()
    cfg = Config(board_port=BOARD_PORT, db_dsn=loaded.db_dsn, run_dir=loaded.run_dir)
    BoardHandler.config = cfg
    server = ThreadingHTTPServer(("127.0.0.1", BOARD_PORT), BoardHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _board_get(path: str) -> str:
    with urllib.request.urlopen(f"http://127.0.0.1:{BOARD_PORT}{path}", timeout=10) as resp:
        return resp.read().decode("utf-8")


def _board_post(path: str, fields: dict[str, str]) -> tuple[int, str]:
    data = urllib.parse.urlencode(fields).encode("utf-8")
    request = urllib.request.Request(
        f"http://127.0.0.1:{BOARD_PORT}{path}", data=data, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as resp:
            return resp.status, resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8")


def _ensure_settings_project(engine, project_id: str, name: str, repo: str | None) -> None:
    """A project row plus its per-node location row for this node's id
    (the run-dir node_id file the board reads)."""
    from pathlib import Path as _Path

    node_id = (_Path(load_config().run_dir) / "node_id").read_text(encoding="utf-8").strip()
    engine.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING",
        (project_id, name),
    )
    engine.execute(
        "INSERT INTO nodes (node_id) VALUES (%s) ON CONFLICT (node_id) DO NOTHING",
        (node_id,),
    )
    if repo is not None:
        engine.execute(
            """INSERT INTO project_locations (project_id, node_id, repo, harness)
               VALUES (%s, %s, %s, 'claude')
               ON CONFLICT (project_id, node_id) DO UPDATE SET repo = EXCLUDED.repo""",
            (project_id, node_id, repo),
        )


def _prepare_run_dir(tmp_path: Path, monkeypatch) -> str:
    """A per-test run dir with a node_id file (a clean machine has none)."""
    run_dir = tmp_path / "run"
    run_dir.mkdir(exist_ok=True)
    node_id = "test-adoption-node"
    (run_dir / "node_id").write_text(node_id + "\n", encoding="utf-8")
    monkeypatch.setenv("WORKFLOW_RUN_DIR", str(run_dir))
    return node_id


@requires_db
def test_board_settings_mcp_install_global(tmp_path: Path, monkeypatch) -> None:
    """The MCP registration is its own item on the Setting page (Register
    MCP server tab): a form with just the harness select, posting to
    /settings/mcp-install. It registers the server GLOBALLY (in the
    harness's global config under HOME) and writes nothing under any
    project dir — no project is picked. It refuses an unknown harness.
    The old /settings URL still lands on the Setting page (General info
    tab, which shows this node's version vs the DB's)."""
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _prepare_run_dir(tmp_path, monkeypatch)
    engine = connect(load_config().db_dsn)
    server, _thread = _start_board()
    try:
        _ensure_settings_project(engine, "test-adoption-settings", "Adoption settings", str(repo))
        setting = _board_get("/settings")
        assert "General info" in setting
        assert "This node's app version" in setting
        mcp = _board_get("/settings?tab=mcp")
        assert "MCP registration (global)" in mcp
        assert 'action="/settings/mcp-install"' in mcp
        hooks = _board_get("/projects?tab=hooks")
        assert "Guard/hook install (project-scoped)" in hooks
        assert 'action="/settings/hooks-install"' in hooks
        assert 'href="/settings"' in _board_get("/")  # the left menu bar links here
        assert 'href="/projects"' in _board_get("/")
        # Claude: global registration only — nothing under the project dir.
        status, body = _board_post("/settings/mcp-install", {"harness": "claude"})
        assert status == 200, body
        # Absolute binary path, never the bare name (no PATH dependence).
        assert json.loads((home / ".claude.json").read_text(encoding="utf-8"))[
            "mcpServers"]["workflow"]["command"] == str(VENV_BIN.resolve())
        assert not (repo / ".claude").exists()
        assert not (repo / ".mcp.json").exists()
        assert not (home / ".claude").exists()
        # Codex: same — global config only, nothing under the project dir.
        status, body = _board_post("/settings/mcp-install", {"harness": "codex"})
        assert status == 200, body
        assert "[mcp_servers.workflow]" in (home / ".codex" / "config.toml").read_text(encoding="utf-8")
        assert not (repo / ".codex").exists()
        assert not (home / ".codex" / "hooks").exists()
        # Refusal: unknown harness.
        status, _ = _board_post("/settings/mcp-install", {"harness": "gemini"})
        assert status == 400
    finally:
        server.shutdown()
        server.server_close()
        engine.execute("DELETE FROM project_locations WHERE project_id LIKE 'test-adoption-%'")
        engine.execute("DELETE FROM projects WHERE project_id LIKE 'test-adoption-%'")
        engine.close()


@requires_db
def test_board_settings_hooks_install_project_scoped(tmp_path: Path, monkeypatch) -> None:
    """The guard/hook install is its own item on the Settings page: a form
    with the project select (explicit confirmation of the install target,
    repo path shown) + harness select, posting to
    /settings/hooks-install. It installs the hooks project-scoped into the
    repo dir and writes nothing to the global harness config. It refuses
    unknown harnesses, unknown projects, and projects with no repo dir."""
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _prepare_run_dir(tmp_path, monkeypatch)
    engine = connect(load_config().db_dsn)
    server, _thread = _start_board()
    try:
        _ensure_settings_project(engine, "test-adoption-settings", "Adoption settings", str(repo))
        _ensure_settings_project(engine, "test-adoption-norepo", "No repo", None)
        settings = _board_get("/projects?tab=hooks")
        assert "test-adoption-settings" in settings
        assert str(repo) in settings  # the install target is shown
        assert "Claude Code" in settings and "Codex" in settings
        # Claude hooks: project-scoped files only — no global config written.
        status, body = _board_post("/settings/hooks-install",
                                   {"project_id": "test-adoption-settings", "harness": "claude"})
        assert status == 200, body
        assert (repo / ".claude" / "settings.json").is_file()
        assert (repo / ".claude" / "hooks" / "domain-guard.sh").is_file()
        assert (repo / ".claude" / "hooks" / "wake-gate.sh").is_file()
        assert not (home / ".claude.json").exists()
        assert not (home / ".claude").exists()
        # Codex hooks: same split — project-scoped only, no global MCP entry.
        status, body = _board_post("/settings/hooks-install",
                                   {"project_id": "test-adoption-settings", "harness": "codex"})
        assert status == 200, body
        assert (repo / ".codex" / "hooks.json").is_file()
        assert (repo / ".codex" / "hooks" / "domain-guard.sh").is_file()
        assert "[mcp_servers.workflow]" not in (repo / ".codex" / "config.toml").read_text(encoding="utf-8")
        assert not (home / ".codex").exists()
        # Refusals.
        status, _ = _board_post("/settings/hooks-install",
                                {"project_id": "test-adoption-settings", "harness": "gemini"})
        assert status == 400
        status, _ = _board_post("/settings/hooks-install",
                                {"project_id": "test-adoption-nope", "harness": "claude"})
        assert status == 400
        status, body = _board_post("/settings/hooks-install",
                                   {"project_id": "test-adoption-norepo", "harness": "claude"})
        assert status == 400 and "no repo directory" in body
    finally:
        server.shutdown()
        server.server_close()
        engine.execute(
            "DELETE FROM config WHERE project_id LIKE 'test-adoption-%' AND scope = 'project'"
        )
        engine.execute("DELETE FROM project_locations WHERE project_id LIKE 'test-adoption-%'")
        engine.execute("DELETE FROM projects WHERE project_id LIKE 'test-adoption-%'")
        engine.close()


@requires_db
def test_board_projects_register_via_init(tmp_path: Path, monkeypatch) -> None:
    """The Projects page (Register project tab) registers a project
    through the board: a form with project id, repo path and harness,
    posting to /projects/register. It runs the same init logic the CLI
    uses (cmd_init): the project row, this node's repo location, and the
    guard/hooks served into the repo dir. It refuses an unknown harness,
    a missing repo dir, and a project already registered on this node."""
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    monkeypatch.setenv("HOME", str(home))
    _prepare_run_dir(tmp_path, monkeypatch)
    engine = connect(load_config().db_dsn)
    server, _thread = _start_board()
    try:
        # The node row must exist: init refuses an unregistered node.
        _ensure_settings_project(engine, "test-adoption-settings", "Adoption settings", str(repo))
        projects = _board_get("/projects")
        assert "Register project" in projects
        assert 'action="/projects/register"' in projects
        status, body = _board_post("/projects/register", {
            "project_id": "test-adoption-board-init",
            "repo_path": str(repo), "harness": "claude"})
        assert status == 200, body
        assert "registered on this node" in body
        assert engine.fetchone(
            "SELECT 1 AS ok FROM projects WHERE project_id = %s",
            ("test-adoption-board-init",)) is not None
        assert engine.fetchone(
            "SELECT 1 AS ok FROM project_locations WHERE project_id = %s",
            ("test-adoption-board-init",)) is not None
        assert (repo / ".claude" / "settings.json").is_file()
        # Refusals: already registered on this node, unknown harness,
        # missing repo dir.
        status, _ = _board_post("/projects/register", {
            "project_id": "test-adoption-board-init",
            "repo_path": str(repo), "harness": "claude"})
        assert status == 400
        status, _ = _board_post("/projects/register", {
            "project_id": "test-adoption-board-init2",
            "repo_path": str(repo), "harness": "gemini"})
        assert status == 400
        status, body = _board_post("/projects/register", {
            "project_id": "test-adoption-board-init2",
            "repo_path": str(tmp_path / "no-such-repo"), "harness": "claude"})
        assert status == 400 and "does not exist" in body
    finally:
        server.shutdown()
        server.server_close()
        engine.execute(
            "DELETE FROM config WHERE project_id LIKE 'test-adoption-%' AND scope = 'project'"
        )
        engine.execute("DELETE FROM project_locations WHERE project_id LIKE 'test-adoption-%'")
        engine.execute("DELETE FROM projects WHERE project_id LIKE 'test-adoption-%'")
        engine.close()
