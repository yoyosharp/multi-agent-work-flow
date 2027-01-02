"""Parity Phase 5: BFF command routes vs service/CLI path trực tiếp.

``projects:register`` ↔ ``cli.cmd_init``, ``guard:install`` ↔
``install_static_resources``, ``settings/mcp:register`` ↔
``register_mcp_global``, ``helpers:bind`` / ``helpers:unbind`` ↔
``roles.bind_helper`` / ``roles.unbind_helper``. So sánh hiệu ứng DB/file
thực tế (bỏ qua id tự tăng, timestamp, đường dẫn tuyệt đối của repo).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from bff_test_support import (  # noqa: E402
    NODE,
    PROJECT,
    build_server,
    cleanup_test_data,
    http_request,
    requires_db,
    seed_fixture,
)
from workflow_app import board_views as bv  # noqa: E402
from workflow_app.board_views.context import human_caller  # noqa: E402
from workflow_app.config import load_config  # noqa: E402
from workflow_app.db import connect, now_epoch  # noqa: E402

BASE = "/api/board/v1"
REGISTER = f"{BASE}/projects:register"
MCP_REGISTER = f"{BASE}/settings/mcp:register"
HELPERS_BIND = f"{BASE}/helpers:bind"
HELPERS_UNBIND = f"{BASE}/helpers:unbind"
PREFIX = "test-bff-p5-par-"


def guard_path(project_id: str) -> str:
    return f"{BASE}/projects/{project_id}/guard:install"


def _csrf(port: int) -> tuple[str, str]:
    boot = http_request(port, f"{BASE}/bootstrap")
    assert boot.status == 200, boot.text[:300]
    token = boot.json()["csrf_token"]
    return token, f"board_csrf={token}"


def post(port: int, path: str, body: dict | None = None):
    token, cookie = _csrf(port)
    headers = {
        "Cookie": cookie,
        "X-Board-CSRF": token,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    payload = json.dumps(body if body is not None else {}).encode("utf-8")
    return http_request(port, path, method="POST", headers=headers, body=payload)


def _ok(result) -> dict:
    assert result.status == 200, (result.status, result.text[:400])
    return result.json()


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    eng = connect(load_config().db_dsn)
    tmp = tmp_path_factory.mktemp("bff-p5-parity")
    home = tmp / "home"
    home.mkdir(parents=True, exist_ok=True)
    old_home = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        seed_fixture(eng, tmp)
        srv = build_server(tmp)
        try:
            yield {"engine": eng, "port": srv.port, "tmp": tmp, "home": home}
        finally:
            srv.close()
    finally:
        if old_home is not None:
            os.environ["HOME"] = old_home
        else:
            os.environ.pop("HOME", None)
        _cleanup_projects(eng)
        cleanup_test_data(eng)
        eng.close()


def _cleanup_projects(eng):
    for table, column in (
        ("project_locations", "project_id"),
        ("config", "project_id"),
        ("projects", "project_id"),
    ):
        eng.execute(
            f"DELETE FROM {table} WHERE {column} LIKE %s", (PREFIX + "%",)
        )


def _mk_repo(tmp_path: Path, name: str) -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# scratch repo\n", encoding="utf-8")
    return repo


def _relative_tree(root: Path) -> list[str]:
    return sorted(
        str(p.relative_to(root)).replace("\\", "/")
        for p in root.rglob("*")
        if p.is_file()
    )


def _norm_paths(items: list[str], repo: Path) -> list[str]:
    text = [str(item) for item in items]
    out = []
    repo_str = str(repo)
    repo_resolved = str(repo.resolve())
    for item in text:
        value = item.replace(repo_resolved, "<REPO>").replace(repo_str, "<REPO>")
        out.append(value)
    return out


def _project_row(eng, project_id: str) -> dict | None:
    row = eng.fetchone(
        """SELECT p.project_id, p.name, p.workflow_version, p.created_at,
                  l.node_id, l.repo, l.harness
           FROM projects p
           JOIN project_locations l ON l.project_id = p.project_id
           WHERE p.project_id = %s AND l.node_id = %s""",
        (project_id, NODE),
    )
    return dict(row) if row is not None else None


def _config_keys(eng, project_id: str) -> set[str]:
    return {
        row["config_key"]
        for row in eng.fetchall(
            "SELECT config_key FROM config WHERE project_id = %s",
            (project_id,),
        )
    }


# ---------------------------------------------------------------------------
# projects:register ↔ cli.cmd_init
# ---------------------------------------------------------------------------


@requires_db
def test_parity_register_project_vs_cli_init(env, tmp_path, monkeypatch):
    from workflow_app.bootstrap import drift_check
    from workflow_app.cli import cmd_init

    port, eng = env["port"], env["engine"]
    run_dir = tmp_path / "cli-run"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "node_id").write_text(NODE + "\n", encoding="utf-8")
    monkeypatch.setenv("WORKFLOW_RUN_DIR", str(run_dir))

    bff_id = PREFIX + "reg-bff"
    cli_id = PREFIX + "reg-cli"
    repo_bff = _mk_repo(tmp_path, "reg-bff-repo")
    repo_cli = _mk_repo(tmp_path, "reg-cli-repo")
    try:
        body = _ok(
            post(
                port,
                REGISTER,
                {
                    "project_id": bff_id,
                    "areas": [
                        {
                            "area_type": "backend",
                            "path": str(repo_bff),
                            "harness": "codex",
                        }
                    ],
                },
            )
        )
        rc = cmd_init(
            argparse.Namespace(
                name=cli_id, location=str(repo_cli), harness="codex"
            )
        )
        assert rc == 0
        row_bff = _project_row(eng, bff_id)
        row_cli = _project_row(eng, cli_id)
        assert row_bff is not None and row_cli is not None
        # Cùng name mặc định (project_id), cùng workflow_version post-v7,
        # cùng harness/node.
        assert row_bff["name"] == bff_id and row_cli["name"] == cli_id
        assert row_bff["workflow_version"] == row_cli["workflow_version"]
        assert row_bff["workflow_version"] is not None
        assert row_bff["harness"] == row_cli["harness"] == "codex"
        assert row_bff["repo"] == str(repo_bff.resolve())
        assert row_cli["repo"] == str(repo_cli.resolve())
        # Config seed từ global giống hệt nhau.
        assert _config_keys(eng, bff_id) == _config_keys(eng, cli_id)
        # Cùng bộ file tĩnh được cài (so tương đối theo repo).
        assert _relative_tree(repo_bff) == _relative_tree(repo_cli)
        assert drift_check("codex", str(repo_bff))["drifted"] == []
        assert drift_check("codex", str(repo_cli))["drifted"] == []
        # Response BFF khớp row vừa tạo.
        assert body["project_id"] == bff_id
        area = body["areas"][0]
        assert area["repo"] == row_bff["repo"]
        assert area["harness"] == "codex"
        assert area["on_this_node"] is True
        assert area["guard_hook_installed"] is True
    finally:
        _cleanup_projects(eng)


@requires_db
def test_parity_register_pre_v7_project_gets_null_version(env, tmp_path, monkeypatch):
    """Repo có .history/ → cả hai đường đều ghi workflow_version NULL."""
    from workflow_app.cli import cmd_init

    port, eng = env["port"], env["engine"]
    run_dir = tmp_path / "cli-run-pre"
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "node_id").write_text(NODE + "\n", encoding="utf-8")
    monkeypatch.setenv("WORKFLOW_RUN_DIR", str(run_dir))
    bff_id = PREFIX + "pre-bff"
    cli_id = PREFIX + "pre-cli"
    repo_bff = _mk_repo(tmp_path, "pre-bff-repo")
    repo_cli = _mk_repo(tmp_path, "pre-cli-repo")
    (repo_bff / ".history").mkdir()
    (repo_cli / ".history").mkdir()
    try:
        _ok(
            post(
                port,
                REGISTER,
                {
                    "project_id": bff_id,
                    "areas": [
                        {
                            "area_type": "backend",
                            "path": str(repo_bff),
                            "harness": "claude",
                        }
                    ],
                },
            )
        )
        assert (
            cmd_init(
                argparse.Namespace(
                    name=cli_id, location=str(repo_cli), harness="claude"
                )
            )
            == 0
        )
        assert _project_row(eng, bff_id)["workflow_version"] is None
        assert _project_row(eng, cli_id)["workflow_version"] is None
    finally:
        _cleanup_projects(eng)


# ---------------------------------------------------------------------------
# guard:install ↔ install_static_resources
# ---------------------------------------------------------------------------


@requires_db
def test_parity_guard_install_vs_install_static_resources(env, tmp_path):
    from workflow_app.bootstrap import (
        guard_hook_installed,
        install_static_resources,
    )

    port, eng = env["port"], env["engine"]
    project_id = PREFIX + "guard"
    repo_bff = _mk_repo(tmp_path, "guard-bff-repo")
    repo_direct = _mk_repo(tmp_path, "guard-direct-repo")
    home = env["home"]
    home_before = _relative_tree(home)
    try:
        _ok(
            post(
                port,
                REGISTER,
                {
                    "project_id": project_id,
                    "areas": [
                        {
                            "area_type": "backend",
                            "path": str(repo_bff),
                            "harness": "codex",
                        }
                    ],
                },
            )
        )
        # Xoá artifacts của lần register để guard:install thực sự cài lại.
        for child in (".codex", ".workflow"):
            target = repo_bff / child
            if target.exists():
                shutil.rmtree(target)
        installed_direct = install_static_resources("codex", str(repo_direct))
        installed_bff = _ok(
            post(
                port,
                guard_path(project_id),
                {"area_id": f"{project_id}:backend", "harness": "codex"},
            )
        )["installed"]
        assert _norm_paths(installed_bff, repo_bff) == _norm_paths(
            installed_direct, repo_direct
        )
        assert _relative_tree(repo_bff) == _relative_tree(repo_direct)
        assert guard_hook_installed("codex", str(repo_bff)) is True
        assert guard_hook_installed("codex", str(repo_direct)) is True
        assert _relative_tree(home) == home_before, (
            "guard:install không được ghi config global HOME"
        )
    finally:
        _cleanup_projects(eng)


# ---------------------------------------------------------------------------
# settings/mcp:register ↔ register_mcp_global
# ---------------------------------------------------------------------------


@requires_db
def test_parity_mcp_register_vs_register_mcp_global(env, tmp_path, monkeypatch):
    from workflow_app.bootstrap import register_mcp_global

    port = env["port"]
    for harness, rel in (
        ("claude", Path(".claude.json")),
        ("codex", Path(".codex") / "config.toml"),
    ):
        home_bff = tmp_path / f"home-bff-{harness}"
        home_direct = tmp_path / f"home-direct-{harness}"
        home_bff.mkdir()
        home_direct.mkdir()
        monkeypatch.setenv("HOME", str(home_bff))
        body = _ok(post(port, MCP_REGISTER, {"harness": harness}))
        monkeypatch.setenv("HOME", str(home_direct))
        note_direct = register_mcp_global(harness)
        text_bff = (home_bff / rel).read_text(encoding="utf-8")
        text_direct = (home_direct / rel).read_text(encoding="utf-8")
        assert text_bff == text_direct
        assert body["harness"] == harness
        assert body["note"].replace(str(home_bff), "<HOME>") == note_direct.replace(
            str(home_direct), "<HOME>"
        )
    monkeypatch.setenv("HOME", str(env["home"]))


# ---------------------------------------------------------------------------
# helpers:bind / helpers:unbind ↔ roles.bind_helper / roles.unbind_helper
# ---------------------------------------------------------------------------


def _fake_agent(tmp_path: Path, name: str) -> subprocess.Popen:
    from workflow_app.roles import is_agent_cmd, proc_cmdline

    if os.name == "nt":
        link = tmp_path / f"{name}.exe"
        base_prefix = Path(sys.base_prefix)
        if not link.exists():
            shutil.copy2(base_prefix / "python.exe", link)
        env = dict(os.environ, PYTHONHOME=str(base_prefix))
        env["PATH"] = str(base_prefix) + os.pathsep + env.get("PATH", "")
        env.pop("__PYVENV_LAUNCHER__", None)
        proc = subprocess.Popen(
            [str(link), "-c", "import time; time.sleep(60)"], env=env
        )
    else:
        link = tmp_path / name
        if not link.exists():
            link.symlink_to(shutil.which("sleep") or "/bin/sleep")
        proc = subprocess.Popen([str(link), "60"])
    import time

    for _ in range(100):
        if is_agent_cmd(proc_cmdline(proc.pid)):
            break
        time.sleep(0.05)
    return proc


def _agent_snapshot(eng, agent_id: str) -> dict | None:
    row = eng.fetchone(
        "SELECT role, project_id, node_id, bound_by, "
        "process_start_time IS NOT NULL AS has_start FROM agents "
        "WHERE agent_id = %s",
        (agent_id,),
    )
    return dict(row) if row is not None else None


def _agent_audit(eng, agent_id: str) -> list[dict]:
    rows = eng.fetchall(
        "SELECT entity, action, actor FROM audit_trail "
        "WHERE entity = 'agent' AND entity_id = %s ORDER BY audit_id",
        (agent_id,),
    )
    return [dict(row) for row in rows]


@requires_db
def test_parity_helper_bind_and_unbind(env, tmp_path):
    from workflow_app.roles import bind_helper as roles_bind_helper
    from workflow_app.roles import unbind_helper as roles_unbind_helper

    port, eng = env["port"], env["engine"]
    caller = human_caller(node_id=NODE)
    proc_bff = _fake_agent(tmp_path, "claude")
    proc_direct = _fake_agent(tmp_path, "codex")
    agent_ids = [f"claude:{proc_bff.pid}", f"codex:{proc_direct.pid}"]
    try:
        # --- bind
        body = _ok(
            post(
                port,
                HELPERS_BIND,
                {"pid": proc_bff.pid, "harness": "claude", "project_id": PROJECT},
            )
        )
        direct = roles_bind_helper(
            eng, proc_direct.pid, "codex", PROJECT, node_id=NODE
        )
        row_bff = _agent_snapshot(eng, body["agent_id"])
        row_direct = _agent_snapshot(eng, direct["agent_id"])
        assert row_bff == row_direct, (row_bff, row_direct)
        assert row_bff["role"] == "helper"
        assert row_bff["bound_by"] == "human"
        assert row_bff["has_start"] is True
        assert row_bff["node_id"] == NODE == row_direct["node_id"]
        assert row_bff["project_id"] == PROJECT == row_direct["project_id"]
        assert body["agent_id"].split(":")[0] == "claude"
        assert direct["agent_id"].split(":")[0] == "codex"
        assert body == {
            "agent_id": f"claude:{proc_bff.pid}",
            "pid": proc_bff.pid,
            "project_id": PROJECT,
        }
        assert direct["agent_id"] == f"codex:{proc_direct.pid}"
        assert _agent_audit(eng, agent_ids[0]) == _agent_audit(eng, agent_ids[1])
        assert _agent_audit(eng, agent_ids[0]) == [
            {"entity": "agent", "action": "bind-helper", "actor": "human"}
        ]

        # --- unbind
        un_bff = _ok(
            post(port, HELPERS_UNBIND, {"pid": proc_bff.pid, "harness": "claude"})
        )
        direct_un = roles_unbind_helper(eng, proc_direct.pid, "codex")
        assert un_bff == {"unbound": 1}
        assert direct_un == {
            "pid": proc_direct.pid,
            "unbound": [f"codex:{proc_direct.pid}"],
        }
        assert _agent_snapshot(eng, agent_ids[0]) is None
        assert _agent_snapshot(eng, agent_ids[1]) is None
        assert _agent_audit(eng, agent_ids[0]) == _agent_audit(eng, agent_ids[1])
        assert [row["action"] for row in _agent_audit(eng, agent_ids[0])] == [
            "bind-helper",
            "unbind-helper",
        ]

        # --- unbind lần nữa (không còn gì) → 0 cả hai đường
        again = _ok(post(port, HELPERS_UNBIND, {"pid": proc_bff.pid}))
        direct_again = roles_unbind_helper(eng, proc_direct.pid)
        assert again == {"unbound": 0}
        assert direct_again["unbound"] == []
    finally:
        for proc in (proc_bff, proc_direct):
            proc.terminate()
            proc.wait(timeout=10)
        for agent_id in agent_ids:
            eng.execute("DELETE FROM agents WHERE agent_id = %s", (agent_id,))
            eng.execute(
                "DELETE FROM audit_trail WHERE entity = 'agent' AND entity_id = %s",
                (agent_id,),
            )


@requires_db
def test_parity_refusals_match_between_bff_and_service(env, tmp_path):
    """Cùng một tình huống từ chối: thông điệp BFF y nguyên thông điệp service."""
    from workflow_app.board_views.errors import BoardCommandRefused
    from workflow_app.roles import RoleError

    port, eng = env["port"], env["engine"]

    # bind pid chết — service ném RoleError, BFF trả 409 refused cùng message
    dead_pid = 778131
    from workflow_app.roles import bind_helper as roles_bind_helper

    with pytest.raises(RoleError) as excinfo:
        roles_bind_helper(
            eng, dead_pid, "claude", PROJECT, node_id=NODE
        )
    result = post(
        port,
        HELPERS_BIND,
        {"pid": dead_pid, "harness": "claude", "project_id": PROJECT},
    )
    assert result.status == 409
    assert result.json()["error"]["message"] == str(excinfo.value)

    # guard trên project chỉ đăng ký ở node khác — service path
    # (ensure_project_on_node) ném cùng message
    from bff_test_support import OTHER_NODE

    missing = PREFIX + "remote-guard"
    eng.execute(
        "INSERT INTO projects (project_id, name, created_at) VALUES (%s, %s, %s) "
        "ON CONFLICT (project_id) DO NOTHING",
        (missing, missing, now_epoch()),
    )
    eng.execute(
        "INSERT INTO project_locations (project_id, node_id, repo, harness, "
        "created_at) VALUES (%s, %s, %s, 'codex', %s)",
        (missing, OTHER_NODE, "/remote/repo", now_epoch()),
    )
    with pytest.raises(BoardCommandRefused) as exc2:
        bv.ensure_project_on_node(eng, bv.human_caller(node_id=NODE), missing, NODE)
    r2 = post(
        port,
        guard_path(missing),
        {"area_id": f"{missing}:backend", "harness": "codex"},
    )
    assert r2.status == 409
    assert r2.json()["error"]["message"] == str(exc2.value)
