"""Isolation harness: scratch DB + isolated env + BFF/legacy subprocesses.

Black-box: talks HTTP to the target checkout's BFF and legacy board.
Seeding uses the target app's own services (grey-box setup only);
assertions are on HTTP surface + DB-visible state via HTTP.
Refuses any non-scratch database. See ../ISOLATION.md.
"""
from __future__ import annotations

import http.client as http_client
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest

SUITE = Path(__file__).resolve().parents[1]
TARGET = Path(os.environ.get("WF_TARGET", SUITE.parent)).resolve()
APP = TARGET / "app"
PROJECT = "wf-fixture"
SCRATCH_MARKERS = ("test", "scratch", "selftest")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _assert_scratch(dsn: str) -> None:
    db = urlparse(dsn).path.lstrip("/")
    if not any(m in db for m in SCRATCH_MARKERS):
        raise RuntimeError(
            f"refusing non-scratch database {db!r}: name must contain "
            f"one of {SCRATCH_MARKERS} (see ISOLATION.md)")


def _ensure_db(dsn: str) -> None:
    """Create scratch DB if missing (install expects DB to exist)."""
    import psycopg
    from urllib.parse import parse_qsl, urlencode
    p = urlparse(dsn)
    db = p.path.lstrip("/")
    admin = p._replace(path="/postgres").geturl()
    with psycopg.connect(admin, autocommit=True) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname=%s", (db,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{db}"')


@pytest.fixture(scope="session")
def stack(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("wf-stack")
    run_dir = tmp / "run"
    run_dir.mkdir()
    pg = None
    dsn = os.environ.get("WF_TEST_DSN", "")
    if not dsn:
        try:
            import pgserver
        except ImportError:
            pytest.skip("BLOCKED-ENV: no WF_TEST_DSN and pgserver not installed")
        pg = pgserver.get_server(tmp / "pgdata")
        dsn = pg.get_uri("workflow_test_suite")
    _assert_scratch(dsn)
    _ensure_db(dsn)

    env = dict(os.environ)
    for k in ("db_url", "db_username", "db_password", "WORKFLOW_DB_DSN"):
        env.pop(k, None)
    parts = urlparse(dsn)
    env.update({
        "WORKFLOW_DOTENV_PATH": str(tmp / "test.env"),
        "WORKFLOW_RUN_DIR": str(run_dir),
        "WORKFLOW_BOARD_PORT": str(_free_port()),
        "WORKFLOW_MCP_PORT": str(_free_port()),
    })
    if parts.hostname:  # TCP: db_* parts (primary form)
        env["db_url"] = f"{parts.hostname}:{parts.port}{parts.path}"
        env["db_username"] = parts.username or "postgres"
        if parts.password:
            env["db_password"] = parts.password
    else:  # unix socket (pgserver): parts cannot express it, DSN fallback
        env["WORKFLOW_DB_DSN"] = dsn
    # grey-box seeding imports target app from source
    sys.path.insert(0, str(APP / "src"))
    for k in ("WORKFLOW_DOTENV_PATH", "WORKFLOW_RUN_DIR", "db_url",
              "db_username", "db_password", "WORKFLOW_DB_DSN"):
        if k in env:
            os.environ[k] = env[k]
        else:
            os.environ.pop(k, None)

    binary = APP / ".venv" / "bin" / "workflow-app"
    cmd = [str(binary)] if binary.exists() else [sys.executable, "-m", "workflow_app"]
    r = subprocess.run(cmd + ["install"], env=env, cwd=APP,
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, f"install failed:\n{r.stdout}\n{r.stderr}"

    seed = _seed(env)
    bff_port, legacy_port = _free_port(), _free_port()
    procs = []
    for args, port in ((["bff", "--port", str(bff_port)], bff_port),
                       (["board"], legacy_port)):
        e = dict(env, WORKFLOW_BOARD_PORT=str(port))
        p = subprocess.Popen(cmd + args, env=e, cwd=APP,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True)
        procs.append(p)
        _wait_http(port, p)
    info = {"bff": bff_port, "legacy": legacy_port, "seed": seed,
            "dsn": dsn, "env": env, "target": TARGET}
    yield info
    for p in procs:
        p.terminate()
    if pg is not None:
        pg.cleanup()


def _wait_http(port: int, proc, timeout: float = 60) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(f"server on {port} exited {proc.returncode}: "
                               f"{proc.stdout.read() if proc.stdout else ''}")
        try:
            status, _, _ = http(port, "GET", "/api/board/v1/bootstrap")
            if status in (200, 404, 503):
                return
        except OSError:
            pass
        time.sleep(0.3)
    raise RuntimeError(f"server on {port} did not come up")


def _seed(env) -> dict:
    from workflow_app.config import load_config
    from workflow_app.db import connect, now_epoch
    from workflow_app.plane import create_task

    engine = connect(load_config().db_dsn)
    now = now_epoch()
    engine.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s,%s) "
        "ON CONFLICT (project_id) DO NOTHING", (PROJECT, PROJECT))
    task = create_task(engine, form_id="feature", project_id=PROJECT,
                       goal="Fixture feature: add greeting endpoint. "
                            "Acceptance: GET /hello returns hello.")
    tid = task["task_id"] if isinstance(task, dict) else str(task)
    engine.close()
    return {"project": PROJECT, "task_id": tid}


def http(port, method, path, body=None, headers=None, raw_host=None):
    conn = http_client.HTTPConnection("127.0.0.1", port, timeout=15)
    data = json.dumps(body).encode() if isinstance(body, (dict, list)) else body
    hdrs = dict(headers or {})
    if data and isinstance(body, (dict, list)):
        hdrs.setdefault("Content-Type", "application/json")
    if raw_host:
        conn.putrequest(method, path, skip_host=True)
        conn.putheader("Host", raw_host)
        for k, v in hdrs.items():
            conn.putheader(k, v)
        conn.endheaders(data)
    else:
        conn.request(method, path, body=data, headers=hdrs)
    resp = conn.getresponse()
    payload = resp.read()
    conn.close()
    try:
        parsed = json.loads(payload)
    except Exception:
        parsed = payload.decode("utf-8", "replace")
    return resp.status, {k.title(): v for k, v in resp.getheaders()}, parsed


@pytest.fixture(scope="session")
def bff(stack):
    def call(method, path, **kw):
        return http(stack["bff"], method, path, **kw)
    call.seed = stack["seed"]
    call.port = stack["bff"]
    return call
