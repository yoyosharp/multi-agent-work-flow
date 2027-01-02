"""Contract tests cho Phase 5: project / settings / helper commands.

``POST /projects:register``, ``POST /projects/{project_id}/guard:install``,
``POST /settings/mcp:register``, ``POST /helpers:bind``,
``POST /helpers:unbind``. Chạy trên socket thật (uvicorn) + DB scratch;
mọi thư mục repo nằm dưới tmp_path, HOME cho MCP register là HOME scratch.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from bff_test_support import (  # noqa: E402
    NODE,
    OTHER_NODE,
    PROJECT,
    build_server,
    cleanup_test_data,
    error_payload,
    http_request,
    make_config,
    requires_db,
    seed_fixture,
    start_server,
)
from workflow_app.bff import create_app  # noqa: E402
from workflow_app.config import load_config  # noqa: E402
from workflow_app.db import connect, now_epoch  # noqa: E402

BASE = "/api/board/v1"
REGISTER = f"{BASE}/projects:register"
MCP_REGISTER = f"{BASE}/settings/mcp:register"
HELPERS_BIND = f"{BASE}/helpers:bind"
HELPERS_UNBIND = f"{BASE}/helpers:unbind"

# Tiền tố riêng cho Phase 5 — không trùng fixture dùng chung ``test-bff-``
# (``PROJECT``/``NODE``/``OTHER_NODE``) nên dọn dẹp không bao giờ đụng fixture.
PREFIX = "test-bff-p5-"


def guard_path(project_id: str) -> str:
    return f"{BASE}/projects/{project_id}/guard:install"


def _csrf(port: int) -> tuple[str, str]:
    boot = http_request(port, f"{BASE}/bootstrap")
    assert boot.status == 200, boot.text[:300]
    token = boot.json()["csrf_token"]
    return token, f"board_csrf={token}"


def post(
    port: int,
    path: str,
    body: dict | None = None,
    *,
    csrf: tuple[str, str] | None = None,
    idempotency_key: str | None = None,
    headers: dict[str, str] | None = None,
):
    token, cookie = csrf if csrf is not None else _csrf(port)
    hdrs = {
        "Cookie": cookie,
        "X-Board-CSRF": token,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if idempotency_key:
        hdrs["Idempotency-Key"] = idempotency_key
    if headers:
        hdrs.update(headers)
    payload = json.dumps(body if body is not None else {}).encode("utf-8")
    return http_request(port, path, method="POST", headers=hdrs, body=payload)


def _assert_error(result, status: int, code: str) -> dict:
    assert result.status == status, (result.status, result.text[:400])
    body = error_payload(result)
    assert body["code"] == code, body
    assert body["message"]
    return body


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    eng = connect(load_config().db_dsn)
    tmp = tmp_path_factory.mktemp("bff-phase5")
    home = tmp / "home"
    home.mkdir(parents=True, exist_ok=True)
    old_home = os.environ.get("HOME")
    os.environ["HOME"] = str(home)
    try:
        seed_fixture(eng, tmp)
        srv = build_server(tmp)
        try:
            yield {
                "engine": eng,
                "port": srv.port,
                "tmp": tmp,
                "home": home,
            }
        finally:
            srv.close()
    finally:
        if old_home is not None:
            os.environ["HOME"] = old_home
        else:
            os.environ.pop("HOME", None)
        cleanup_phase5(eng)
        eng.close()


def cleanup_phase5(eng):
    """Dọn mọi dòng do các test Phase 5 tạo (chỉ tiền tố ``test-bff-p5-``)."""
    eng.execute("DELETE FROM agents WHERE agent_id LIKE %s", (PREFIX + "%",))
    eng.execute(
        "DELETE FROM agents WHERE project_id LIKE %s", (PREFIX + "%",)
    )
    eng.execute(
        "DELETE FROM project_locations WHERE project_id LIKE %s",
        (PREFIX + "%",),
    )
    eng.execute(
        "DELETE FROM config WHERE project_id LIKE %s", (PREFIX + "%",)
    )
    eng.execute("DELETE FROM projects WHERE project_id LIKE %s", (PREFIX + "%",))


def _mk_repo(tmp_path: Path, name: str) -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# scratch repo\n", encoding="utf-8")
    return repo


def _fake_agent(tmp_path: Path, name: str = "claude") -> subprocess.Popen:
    """Tiến trình sống có cmdline là agent CLI (copy python.exe thành claude.exe)."""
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
    for _ in range(100):
        if is_agent_cmd(proc_cmdline(proc.pid)):
            break
        time.sleep(0.05)
    return proc


# ---------------------------------------------------------------------------
# projects:register
# ---------------------------------------------------------------------------


@requires_db
def test_register_project_success_and_idempotent_replay(env, tmp_path):
    port = env["port"]
    eng = env["engine"]
    project_id = PREFIX + "reg-ok"
    repo = _mk_repo(tmp_path, "reg-ok-repo")
    body = {
        "project_id": project_id,
        "name": "Scratch Reg",
        "areas": [
            {"area_type": "backend", "path": str(repo), "harness": "codex"}
        ],
    }
    try:
        first = post(port, REGISTER, body, idempotency_key="reg-ok-1")
        assert first.status == 200, first.text[:400]
        data = first.json()
        assert data["project_id"] == project_id
        assert len(data["areas"]) == 1
        area = data["areas"][0]
        assert area["area_id"] == f"{project_id}:backend"
        assert area["area_type"] == "backend"
        assert area["repo"] == str(repo.resolve())
        assert area["harness"] == "codex"
        assert area["on_this_node"] is True
        assert area["guard_hook_installed"] is True
        assert area["guard_status"] == "installed"
        row = eng.fetchone(
            "SELECT project_id, name FROM projects WHERE project_id = %s",
            (project_id,),
        )
        assert row["name"] == "Scratch Reg"
        loc = eng.fetchone(
            "SELECT repo, harness FROM project_locations "
            "WHERE project_id = %s AND node_id = %s",
            (project_id, NODE),
        )
        assert loc["repo"] == str(repo.resolve()) and loc["harness"] == "codex"
        cfg = eng.fetchall(
            "SELECT config_key FROM config WHERE project_id = %s", (project_id,)
        )
        assert cfg, "project config phải được seed từ global"
        # Replay cùng Idempotency-Key -> cùng body, không chạy lại service
        replay = post(port, REGISTER, body, idempotency_key="reg-ok-1")
        assert replay.status == 200
        assert replay.json() == data
        locs = eng.fetchall(
            "SELECT 1 FROM project_locations WHERE project_id = %s",
            (project_id,),
        )
        assert len(locs) == 1
    finally:
        cleanup_phase5(eng)


@requires_db
def test_register_project_refusals_verbatim(env, tmp_path):
    port = env["port"]
    repo = _mk_repo(tmp_path, "reg-refuse-repo")
    missing = tmp_path / "does-not-exist"
    # Thiếu thư mục repo
    r = post(
        port,
        REGISTER,
        {
            "project_id": PREFIX + "reg-nodir",
            "areas": [
                {"area_type": "backend", "path": str(missing), "harness": "codex"}
            ],
        },
    )
    body = _assert_error(r, 409, "refused")
    assert "does not exist" in body["message"]
    # Harness lạ
    r = post(
        port,
        REGISTER,
        {
            "project_id": PREFIX + "reg-badharness",
            "areas": [
                {"area_type": "backend", "path": str(repo), "harness": "vim"}
            ],
        },
    )
    body = _assert_error(r, 409, "refused")
    assert body["message"] == "unknown harness 'vim' (only claude and codex)"
    # Nhiều area / area_type khác backend
    r = post(
        port,
        REGISTER,
        {
            "project_id": PREFIX + "reg-two",
            "areas": [
                {"area_type": "backend", "path": str(repo), "harness": "codex"},
                {"area_type": "backend", "path": str(repo), "harness": "codex"},
            ],
        },
    )
    body = _assert_error(r, 409, "refused")
    assert "exactly one backend area" in body["message"]
    r = post(
        port,
        REGISTER,
        {
            "project_id": PREFIX + "reg-frontend",
            "areas": [
                {"area_type": "frontend", "path": str(repo), "harness": "codex"}
            ],
        },
    )
    body = _assert_error(r, 409, "refused")
    assert "only the backend area is supported" in body["message"]
    # Đã đăng ký trên node này -> từ chối nguyên văn
    project_id = PREFIX + "reg-dupe"
    ok = post(
        port,
        REGISTER,
        {
            "project_id": project_id,
            "areas": [
                {"area_type": "backend", "path": str(repo), "harness": "codex"}
            ],
        },
    )
    assert ok.status == 200, ok.text[:300]
    again = post(
        port,
        REGISTER,
        {
            "project_id": project_id,
            "areas": [
                {"area_type": "backend", "path": str(repo), "harness": "codex"}
            ],
        },
    )
    body = _assert_error(again, 409, "refused")
    assert (
        body["message"]
        == f"project {project_id!r} is already registered on this node — refusing"
    )
    # Dọn để module fixture không thấy rác
    env["engine"].execute(
        "DELETE FROM project_locations WHERE project_id = %s", (project_id,)
    )
    env["engine"].execute(
        "DELETE FROM config WHERE project_id = %s", (project_id,)
    )
    env["engine"].execute(
        "DELETE FROM projects WHERE project_id = %s", (project_id,)
    )


@requires_db
def test_register_project_unknown_keys_and_node_never_from_body(env, tmp_path):
    """node_id/actor trong body không được đọc — node luôn từ server."""
    port = env["port"]
    repo = _mk_repo(tmp_path, "reg-body-repo")
    project_id = PREFIX + "reg-body"
    try:
        r = post(
            port,
            REGISTER,
            {
                "project_id": project_id,
                "node_id": "evil-node",
                "actor": "plane",
                "role": "plane",
                "areas": [
                    {"area_type": "backend", "path": str(repo), "harness": "codex"}
                ],
            },
        )
        assert r.status == 200, r.text[:300]
        row = env["engine"].fetchone(
            "SELECT node_id FROM project_locations WHERE project_id = %s",
            (project_id,),
        )
        assert row["node_id"] == NODE
    finally:
        cleanup_phase5(env["engine"])


@requires_db
def test_register_project_partial_failure_is_reported_honestly(env, tmp_path):
    """Lỗi sau khi đã ghi DB: báo rõ phần đã ghi, không giả vờ rollback."""
    port = env["port"]
    eng = env["engine"]
    project_id = PREFIX + "reg-partial"
    repo = _mk_repo(tmp_path, "reg-partial-repo")
    import workflow_app.bootstrap as bootstrap_mod

    original = bootstrap_mod.install_static_resources

    def boom(*_args, **_kwargs):
        raise OSError("simulated static install failure")

    bootstrap_mod.install_static_resources = boom
    try:
        r = post(
            port,
            REGISTER,
            {
                "project_id": project_id,
                "areas": [
                    {"area_type": "backend", "path": str(repo), "harness": "codex"}
                ],
            },
        )
        body = _assert_error(r, 409, "refused")
        assert "recorded on this node, but static install failed" in body["message"]
        assert "simulated static install failure" in body["message"]
        row = eng.fetchone(
            "SELECT 1 AS ok FROM project_locations WHERE project_id = %s",
            (project_id,),
        )
        assert row is not None, "DB row đã ghi phải còn (không fake rollback)"
    finally:
        bootstrap_mod.install_static_resources = original
        cleanup_phase5(eng)


# ---------------------------------------------------------------------------
# projects/{project_id}/guard:install
# ---------------------------------------------------------------------------


@requires_db
def test_guard_install_success_scoped_and_no_global(env, tmp_path):
    port = env["port"]
    eng = env["engine"]
    project_id = PREFIX + "guard-ok"
    repo = _mk_repo(tmp_path, "guard-ok-repo")
    ok = post(
        port,
        REGISTER,
        {
            "project_id": project_id,
            "areas": [
                {"area_type": "backend", "path": str(repo), "harness": "codex"}
            ],
        },
    )
    assert ok.status == 200, ok.text[:300]
    home = env["home"]
    before = sorted(
        str(p.relative_to(home)) for p in home.rglob("*") if p.is_file()
    )
    r = post(
        port,
        guard_path(project_id),
        {"area_id": f"{project_id}:backend", "harness": "codex"},
    )
    assert r.status == 200, r.text[:400]
    data = r.json()
    assert isinstance(data["installed"], list) and data["installed"]
    assert any(".codex" in item or "hooks" in item for item in data["installed"])
    after = sorted(
        str(p.relative_to(home)) for p in home.rglob("*") if p.is_file()
    )
    assert after == before, "guard:install không được đụng config global HOME"
    assert (repo / ".codex").exists(), "guard phải ghi file vào repo"
    from workflow_app.bootstrap import guard_hook_installed

    assert guard_hook_installed("codex", str(repo)) is True
    cleanup_phase5(eng)


@requires_db
def test_guard_install_refusals_verbatim(env, tmp_path):
    port = env["port"]
    repo = _mk_repo(tmp_path, "guard-refuse-repo")
    project_id = PREFIX + "guard-refuse"
    ok = post(
        port,
        REGISTER,
        {
            "project_id": project_id,
            "areas": [
                {"area_type": "backend", "path": str(repo), "harness": "codex"}
            ],
        },
    )
    assert ok.status == 200, ok.text[:300]
    # area_id không thuộc project
    r = post(
        port,
        guard_path(project_id),
        {"area_id": "other:backend", "harness": "codex"},
    )
    body = _assert_error(r, 409, "refused")
    assert "does not belong to project" in body["message"]
    # harness lạ
    r = post(
        port,
        guard_path(project_id),
        {"area_id": f"{project_id}:backend", "harness": "vim"},
    )
    body = _assert_error(r, 409, "refused")
    assert body["message"] == "unknown harness 'vim' (only claude and codex)"
    # project không tồn tại
    r = post(
        port,
        guard_path(PREFIX + "guard-missing"),
        {"area_id": f"{PREFIX}guard-missing:backend", "harness": "codex"},
    )
    body = _assert_error(r, 409, "refused")
    assert body["message"] == f"no such project: {PREFIX + 'guard-missing'!r}"
    # repo không còn trên đĩa
    shutil.rmtree(repo)
    r = post(
        port,
        guard_path(project_id),
        {"area_id": f"{project_id}:backend", "harness": "codex"},
    )
    body = _assert_error(r, 409, "refused")
    assert "has no repo directory on this machine" in body["message"]
    cleanup_phase5(env["engine"])


@requires_db
def test_guard_install_refuses_project_only_on_other_node(env, tmp_path):
    port = env["port"]
    eng = env["engine"]
    project_id = PREFIX + "guard-remote"
    repo = _mk_repo(tmp_path, "guard-remote-repo")
    now = now_epoch()
    eng.execute(
        "INSERT INTO projects (project_id, name, created_at) VALUES (%s, %s, %s) "
        "ON CONFLICT (project_id) DO NOTHING",
        (project_id, project_id, now),
    )
    eng.execute(
        "INSERT INTO project_locations (project_id, node_id, repo, harness, "
        "created_at) VALUES (%s, %s, %s, 'codex', %s)",
        (project_id, OTHER_NODE, str(repo), now),
    )
    try:
        r = post(
            port,
            guard_path(project_id),
            {"area_id": f"{project_id}:backend", "harness": "codex"},
        )
        body = _assert_error(r, 409, "refused")
        assert (
            body["message"]
            == f"project {project_id!r} is not registered on this node"
        )
    finally:
        cleanup_phase5(eng)


# ---------------------------------------------------------------------------
# settings/mcp:register
# ---------------------------------------------------------------------------


@requires_db
def test_mcp_register_writes_global_home_and_returns_note(env):
    port = env["port"]
    eng = env["engine"]
    home = env["home"]
    tables_before = {
        table: eng.fetchone(f"SELECT COUNT(*) AS n FROM {table}")["n"]
        for table in ("projects", "project_locations", "agents", "config")
    }
    for harness in ("claude", "codex"):
        r = post(port, MCP_REGISTER, {"harness": harness})
        assert r.status == 200, r.text[:400]
        data = r.json()
        assert data["harness"] == harness
        assert data["note"]
    assert (home / ".claude.json").is_file()
    assert (home / ".codex" / "config.toml").is_file()
    claude_cfg = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    assert "workflow" in claude_cfg.get("mcpServers", {})
    codex_cfg = (home / ".codex" / "config.toml").read_text(encoding="utf-8")
    assert "[mcp_servers.workflow]" in codex_cfg
    tables_after = {
        table: eng.fetchone(f"SELECT COUNT(*) AS n FROM {table}")["n"]
        for table in ("projects", "project_locations", "agents", "config")
    }
    assert tables_after == tables_before, "mcp:register không được đụng project rows"


@requires_db
def test_mcp_register_unknown_harness_refused_verbatim(env):
    port = env["port"]
    r = post(port, MCP_REGISTER, {"harness": "vim"})
    body = _assert_error(r, 409, "refused")
    assert body["message"] == "unknown harness 'vim' (only claude and codex)"


@requires_db
def test_mcp_register_maps_value_error_to_refusal(env, monkeypatch):
    """merge_claude_mcp ValueError (JSON hỏng) -> 409 refused, không 500."""
    import workflow_app.bootstrap as bootstrap_mod

    def boom(_harness, _cmd=None):
        raise ValueError("cannot merge ~/.claude.json: invalid JSON: boom")

    monkeypatch.setattr(bootstrap_mod, "register_mcp_global", boom)
    r = post(env["port"], MCP_REGISTER, {"harness": "claude"})
    body = _assert_error(r, 409, "refused")
    assert "invalid JSON" in body["message"]


# ---------------------------------------------------------------------------
# helpers:bind / helpers:unbind
# ---------------------------------------------------------------------------


@requires_db
def test_helper_bind_and_unbind_success(env, tmp_path):
    port = env["port"]
    eng = env["engine"]
    proc = _fake_agent(tmp_path)
    try:
        r = post(
            port,
            HELPERS_BIND,
            {"pid": proc.pid, "harness": "claude", "project_id": PROJECT},
        )
        assert r.status == 200, r.text[:400]
        data = r.json()
        assert set(data) == {"agent_id", "pid", "project_id"}
        assert data["pid"] == proc.pid and data["project_id"] == PROJECT
        assert data["agent_id"] == f"claude:{proc.pid}"
        row = eng.fetchone(
            "SELECT role, node_id, bound_by, process_start_time FROM agents "
            "WHERE agent_id = %s",
            (data["agent_id"],),
        )
        assert row["role"] == "helper" and row["node_id"] == NODE
        assert row["bound_by"] == "human"
        assert row["process_start_time"] is not None
        audit = eng.fetchone(
            "SELECT action, actor FROM audit_trail WHERE entity_id = %s "
            "ORDER BY audit_id DESC LIMIT 1",
            (data["agent_id"],),
        )
        assert audit["action"] == "bind-helper" and audit["actor"] == "human"
        unbind = post(
            port, HELPERS_UNBIND, {"pid": proc.pid, "harness": "claude"}
        )
        assert unbind.status == 200, unbind.text[:300]
        assert unbind.json() == {"unbound": 1}
        assert (
            eng.fetchone("SELECT 1 FROM agents WHERE agent_id = %s", (data["agent_id"],))
            is None
        )
        audit = eng.fetchone(
            "SELECT action FROM audit_trail WHERE entity_id = %s "
            "ORDER BY audit_id DESC LIMIT 1",
            (data["agent_id"],),
        )
        assert audit["action"] == "unbind-helper"
        again = post(port, HELPERS_UNBIND, {"pid": proc.pid})
        assert again.status == 200 and again.json() == {"unbound": 0}
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        eng.execute(
            "DELETE FROM agents WHERE pid = %s", (proc.pid,)
        )


@requires_db
def test_helper_bind_refusals_verbatim(env):
    port = env["port"]
    eng = env["engine"]
    # pid chết
    r = post(
        port,
        HELPERS_BIND,
        {"pid": 778123, "harness": "claude", "project_id": PROJECT},
    )
    body = _assert_error(r, 409, "refused")
    assert "is not alive" in body["message"]
    # pid <= 0
    r = post(
        port,
        HELPERS_BIND,
        {"pid": 0, "harness": "claude", "project_id": PROJECT},
    )
    body = _assert_error(r, 409, "refused")
    assert "is not a real process id" in body["message"]
    # project không tồn tại trên node này
    r = post(
        port,
        HELPERS_BIND,
        {"pid": 778124, "harness": "claude", "project_id": PREFIX + "nope"},
    )
    body = _assert_error(r, 409, "refused")
    assert body["message"] == (
        f"project {PREFIX + 'nope'!r} is not registered on this node"
    )
    # project chỉ có ở node khác
    now = now_epoch()
    eng.execute(
        "INSERT INTO projects (project_id, name, created_at) VALUES (%s, %s, %s) "
        "ON CONFLICT (project_id) DO NOTHING",
        (PREFIX + "remote", PREFIX + "remote", now),
    )
    eng.execute(
        "INSERT INTO project_locations (project_id, node_id, repo, harness, "
        "created_at) VALUES (%s, %s, %s, 'codex', %s)",
        (PREFIX + "remote", OTHER_NODE, "/remote/repo", now),
    )
    try:
        r = post(
            port,
            HELPERS_BIND,
            {"pid": 778125, "harness": "claude", "project_id": PREFIX + "remote"},
        )
        body = _assert_error(r, 409, "refused")
        assert body["message"] == (
            f"project {PREFIX + 'remote'!r} is not registered on this node"
        )
    finally:
        cleanup_phase5(eng)


@requires_db
def test_helper_bind_non_agent_process_refused(env, tmp_path):
    """PID sống nhưng cmdline không phải agent CLI -> từ chối nguyên văn."""
    port = env["port"]
    # Dùng chính tiến trình python đang chạy (cmdline không phải claude/codex)
    r = post(
        port,
        HELPERS_BIND,
        {"pid": os.getpid(), "harness": "claude", "project_id": PROJECT},
    )
    body = _assert_error(r, 409, "refused")
    assert "is not an agent CLI process" in body["message"]


@requires_db
def test_helper_bind_unknown_harness_refused(env, tmp_path):
    port = env["port"]
    proc = _fake_agent(tmp_path, "claude")
    try:
        r = post(
            port,
            HELPERS_BIND,
            {"pid": proc.pid, "harness": "vim", "project_id": PROJECT},
        )
        body = _assert_error(r, 409, "refused")
        assert body["message"] == "unknown harness 'vim' (only claude and codex)"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


# ---------------------------------------------------------------------------
# CSRF / 422 / node_not_registered / DB-down / audit
# ---------------------------------------------------------------------------


@requires_db
def test_phase5_csrf_missing_and_mismatch_403(env):
    port = env["port"]
    token, cookie = _csrf(port)
    for path, body in [
        (REGISTER, {"project_id": PREFIX + "x", "areas": []}),
        (guard_path(PREFIX + "x"), {"area_id": "x:backend", "harness": "codex"}),
        (MCP_REGISTER, {"harness": "codex"}),
        (HELPERS_BIND, {"pid": 1, "harness": "codex", "project_id": PROJECT}),
        (HELPERS_UNBIND, {"pid": 1}),
    ]:
        missing = post(port, path, body, csrf=("", ""))
        _assert_error(missing, 403, "csrf_failed")
        mismatch = post(
            port,
            path,
            body,
            csrf=("bad-token", f"board_csrf={cookie.split('=', 1)[1]}"),
        )
        _assert_error(mismatch, 403, "csrf_failed")


@requires_db
def test_phase5_node_not_registered_without_node_id_file(tmp_path):
    """Không có node_id file -> 409 node_not_registered cho register/guard/bind."""
    run_dir = tmp_path / "no-node-run"
    srv = start_server(
        lambda port: create_app(make_config(run_dir, port), port=port)
    )
    try:
        token = srv.app.state.csrf_token
        csrf = (token, f"board_csrf={token}")
        repo = tmp_path / "repo"
        repo.mkdir()
        for path, body in [
            (
                REGISTER,
                {
                    "project_id": PREFIX + "no-node",
                    "areas": [
                        {
                            "area_type": "backend",
                            "path": str(repo),
                            "harness": "codex",
                        }
                    ],
                },
            ),
            (
                guard_path(PREFIX + "no-node"),
                {"area_id": f"{PREFIX}no-node:backend", "harness": "codex"},
            ),
            (
                HELPERS_BIND,
                {"pid": 778126, "harness": "codex", "project_id": PROJECT},
            ),
        ]:
            r = post(srv.port, path, body, csrf=csrf)
            detail = _assert_error(r, 409, "node_not_registered")
            assert "no node_id on this node" in detail["message"]
    finally:
        srv.close()


@requires_db
def test_phase5_db_down_returns_503(tmp_path):
    def fail_engine(_dsn: str):
        raise ConnectionError("simulated central DB down")

    srv = build_server(tmp_path, engine_factory=fail_engine)
    try:
        token = srv.app.state.csrf_token
        csrf = (token, f"board_csrf={token}")
        for path, body in [
            (REGISTER, {"project_id": PREFIX + "x", "areas": []}),
            (guard_path(PREFIX + "x"), {"area_id": "x:backend", "harness": "codex"}),
            (MCP_REGISTER, {"harness": "codex"}),
            (HELPERS_BIND, {"pid": 1, "harness": "codex", "project_id": PROJECT}),
            (HELPERS_UNBIND, {"pid": 1}),
        ]:
            r = post(srv.port, path, body, csrf=csrf)
            _assert_error(r, 503, "db_unavailable")
    finally:
        srv.close()


@requires_db
def test_phase5_bad_body_returns_422(env):
    port = env["port"]
    for path, body in [
        (REGISTER, {"areas": []}),
        (REGISTER, {"project_id": PREFIX + "x", "areas": "nope"}),
        (guard_path(PREFIX + "x"), {"harness": "codex"}),
        (MCP_REGISTER, {}),
        (HELPERS_BIND, {"pid": "abc", "harness": "codex", "project_id": PROJECT}),
        (HELPERS_UNBIND, {}),
    ]:
        r = post(port, path, body)
        detail = _assert_error(r, 422, "validation_error")
        assert detail["details"]["fields"]


def test_phase5_request_schemas_have_no_node_actor_role_fields(tmp_path):
    """Không schema request nào của Phase 5 nhận node_id/actor/role."""
    app = create_app(make_config(tmp_path, 18899), port=18899)
    components = app.openapi()["components"]["schemas"]
    for name in (
        "ProjectRegisterRequest",
        "ProjectAreaInput",
        "GuardInstallRequest",
        "McpRegisterRequest",
        "HelperBindRequest",
        "HelperUnbindRequest",
    ):
        props = set(components[name].get("properties", {}))
        assert not (props & {"node_id", "actor", "role"}), (name, props)
    # Shape dự phòng 7.1 có trong schemas.py nhưng KHÔNG được expose qua
    # OpenAPI (không route nào tham chiếu) và không có route areas:add.
    from workflow_app.bff.schemas import ProjectAreaAddRequest

    assert set(ProjectAreaAddRequest.model_fields) == {
        "area_type",
        "path",
        "harness",
    }
    assert "ProjectAreaAddRequest" not in components
    paths = set(app.openapi()["paths"])
    assert not any("areas:add" in path for path in paths)


@requires_db
def test_phase5_idempotent_replay_runs_once(env, tmp_path):
    port = env["port"]
    eng = env["engine"]
    proc = _fake_agent(tmp_path, "claude")
    try:
        body = {
            "pid": proc.pid,
            "harness": "claude",
            "project_id": PROJECT,
        }
        first = post(port, HELPERS_BIND, body, idempotency_key="hb-1")
        assert first.status == 200, first.text[:300]
        second = post(port, HELPERS_BIND, body, idempotency_key="hb-1")
        assert second.status == 200 and second.json() == first.json()
        binds = eng.fetchall(
            "SELECT audit_id FROM audit_trail WHERE entity_id = %s "
            "AND action = 'bind-helper'",
            (first.json()["agent_id"],),
        )
        assert len(binds) == 1, "replay không được ghi audit lần hai"
        un = post(
            port,
            HELPERS_UNBIND,
            {"pid": proc.pid},
            idempotency_key="hu-1",
        )
        assert un.status == 200 and un.json() == {"unbound": 1}
        un2 = post(
            port,
            HELPERS_UNBIND,
            {"pid": proc.pid},
            idempotency_key="hu-1",
        )
        assert un2.status == 200 and un2.json() == {"unbound": 1}
    finally:
        proc.terminate()
        proc.wait(timeout=10)
        eng.execute("DELETE FROM agents WHERE pid = %s", (proc.pid,))


@requires_db
def test_phase5_responses_never_leak_secrets(env, tmp_path, monkeypatch):
    """DSN/password/token/env value không bao giờ lọt trong /settings hay response mới."""
    port = env["port"]
    eng = env["engine"]
    secret_value = "super-secret-xyz-9876"
    # Cấu hình config global chứa secret để /settings phải redact
    eng.execute(
        "INSERT INTO config (config_key, scope, project_id, config_value) "
        "VALUES ('mcp_test_entry', 'global', NULL, %s) "
        "ON CONFLICT DO NOTHING",
        (json.dumps({"env": {"API_TOKEN": secret_value}, "password": secret_value}),),
    )
    settings = http_request(port, f"{BASE}/settings?tab=mcp")
    assert settings.status == 200
    assert secret_value not in settings.text
    repo = _mk_repo(tmp_path, "redact-repo")
    project_id = PREFIX + "redact"
    register = post(
        port,
        REGISTER,
        {
            "project_id": project_id,
            "areas": [
                {"area_type": "backend", "path": str(repo), "harness": "codex"}
            ],
        },
    )
    assert register.status == 200, register.text[:300]
    guard = post(
        port,
        guard_path(project_id),
        {"area_id": f"{project_id}:backend", "harness": "codex"},
    )
    assert guard.status == 200, guard.text[:300]
    mcp = post(port, MCP_REGISTER, {"harness": "claude"})
    assert mcp.status == 200, mcp.text[:300]
    dsn = load_config().db_dsn
    for response in (register, guard, mcp):
        text = response.text
        assert "postgresql://" not in text
        assert secret_value not in text
        if dsn:
            assert dsn not in text
    cleanup_phase5(eng)
    eng.execute(
        "DELETE FROM config WHERE config_key = 'mcp_test_entry' AND scope = 'global'"
    )
