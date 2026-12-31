"""Shared fixtures/helpers for Board BFF Phase 2 tests.

The helpers start a real uvicorn server on an ephemeral loopback port and
talk to it with stdlib ``http.client`` so Host/Origin/body-cap behaviour is
exercised at the socket boundary, not through an ASGI test shortcut.
"""

from __future__ import annotations

import http.client
import json
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import pytest

from workflow_app.config import Config, load_config
from workflow_app.db import connect, now_epoch

PROJECT = "test-bff-project"
NODE = "test-bff-node"
OTHER_NODE = "test-bff-other-node"
PREFIX = "test-bff-"


def db_available() -> bool:
    try:
        engine = connect(load_config().db_dsn)
        try:
            return bool(engine.health().get("ok"))
        finally:
            engine.close()
    except Exception:
        return False


requires_db = pytest.mark.skipif(not db_available(), reason="no local Postgres")


def make_config(run_dir: Path, port: int, *, dsn: str | None = None) -> Config:
    return Config(
        db_dsn=dsn or load_config().db_dsn,
        board_port=port,
        board_host="127.0.0.1",
        run_dir=str(run_dir),
        harness="codex",
    )


def write_node_id(run_dir: Path, node_id: str = NODE) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "node_id").write_text(node_id, encoding="utf-8")


TASK_TABLES = (
    "slot_resolutions",
    "slot_attempts",
    "qa",
    "inbox",
    "notices",
    "worklog",
    "decisions",
    "claims",
    "artifacts",
    "reviews",
)


def cleanup_test_data(engine) -> None:
    for table in TASK_TABLES:
        try:
            engine.execute(
                f"DELETE FROM {table} WHERE task_id LIKE %s", (PREFIX + "%",)
            )
        except Exception:
            pass
    statements = [
        (
            "DELETE FROM pending_items WHERE project_id = %s OR body LIKE %s",
            (PROJECT, PREFIX + "%"),
        ),
        (
            "DELETE FROM agents WHERE task_id LIKE %s OR node_id = %s "
            "OR node_id = %s OR agent_id LIKE %s",
            (PREFIX + "%", NODE, OTHER_NODE, PREFIX + "%"),
        ),
        ("DELETE FROM tasks WHERE task_id LIKE %s", (PREFIX + "%",)),
        ("DELETE FROM project_locations WHERE project_id = %s", (PROJECT,)),
        (
            "DELETE FROM nodes WHERE node_id IN (%s, %s)",
            (NODE, OTHER_NODE),
        ),
        ("DELETE FROM projects WHERE project_id = %s", (PROJECT,)),
    ]
    for sql, params in statements:
        try:
            engine.execute(sql, params)
        except Exception:
            pass


def seed_fixture(engine, tmp_path: Path) -> dict[str, Any]:
    """Seed a deterministic, prefixed fixture set for the BFF tests."""
    from workflow_app.decisiveness import record_resolution
    from workflow_app.human import fill_decision
    from workflow_app.pending import add_pending
    from workflow_app.plane import create_task
    from workflow_app.roles import declare_role
    from workflow_app.worker import ask_qa

    cleanup_test_data(engine)
    now = now_epoch()
    engine.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING",
        (PROJECT, PROJECT),
    )
    engine.execute(
        "INSERT INTO nodes (node_id, created_at) VALUES (%s, %s), (%s, %s) "
        "ON CONFLICT (node_id) DO NOTHING",
        (NODE, now, OTHER_NODE, now),
    )
    repo = tmp_path / "repo"
    repo.mkdir(parents=True, exist_ok=True)
    (repo / "readable.md").write_text("# Readable\n\nhello bff\n", encoding="utf-8")
    (tmp_path / "outside.md").write_text("outside secret\n", encoding="utf-8")
    engine.execute(
        "INSERT INTO project_locations (project_id, node_id, repo, harness, "
        "created_at, created_by, updated_at, updated_by) "
        "VALUES (%s, %s, %s, 'codex', %s, 'human', %s, 'human') "
        "ON CONFLICT (project_id, node_id) DO UPDATE SET repo = EXCLUDED.repo",
        (PROJECT, NODE, str(repo), now, now),
    )

    main = create_task(
        engine, "feature", "test bff main goal", PROJECT, task_id=PREFIX + "main"
    )
    waiting = create_task(
        engine,
        "feature",
        "test bff waiting goal",
        PROJECT,
        task_id=PREFIX + "waiting",
    )
    engine.execute(
        "UPDATE tasks SET status = 'WAITING_FOR_REVIEW' WHERE task_id = %s",
        (waiting["task_id"],),
    )
    cancel = create_task(
        engine, "feature", "test bff cancel goal", PROJECT, task_id=PREFIX + "cancel"
    )
    engine.execute(
        "UPDATE tasks SET status = 'CANCEL' WHERE task_id = %s",
        (cancel["task_id"],),
    )
    delivered = create_task(
        engine,
        "feature",
        "test bff delivered goal",
        PROJECT,
        task_id=PREFIX + "delivered",
    )
    engine.execute(
        "UPDATE tasks SET status = 'DELIVERED' WHERE task_id = %s",
        (delivered["task_id"],),
    )

    task_id = main["task_id"]
    worker = declare_role(
        engine,
        "worker",
        pid=992101,
        harness="codex",
        task_id=task_id,
        node_id=NODE,
        project_id=PROJECT,
    )["agent_id"]
    qa = ask_qa(
        engine,
        task_id,
        "which colour?",
        agent_id=worker,
        slot_ref="1",
        human_trigger="human-only-info",
    )
    decision = fill_decision(engine, task_id, "charter-gate", "proceed")
    record_resolution(
        engine,
        task_id,
        "D",
        "1",
        "cache TTL",
        "60s",
        "worker",
        "config",
        "high",
        "adopted",
        author=worker,
    )
    pending = add_pending(
        engine,
        PREFIX + "idea",
        source="plane",
        author="plane",
        project_id=PROJECT,
    )
    engine.execute(
        "INSERT INTO notices (task_id, recipient_role, notice_type, body, "
        "is_pending, created_at) VALUES (%s, 'worker', 'spawn_unavailable', "
        "%s, true, %s)",
        (task_id, json.dumps({"message": "codex binary missing"}), now),
    )
    for index in range(5):
        engine.execute(
            "INSERT INTO worklog (task_id, agent_id, entry, created_at, "
            "created_by) VALUES (%s, %s, %s, %s, 'human')",
            (task_id, worker, f"trace-entry-{index}", now + index),
        )
    engine.execute(
        "INSERT INTO agents (agent_id, pid, harness, role, project_id, "
        "node_id, bound_by, created_at) VALUES "
        "(%s, 992999, 'codex', 'helper', %s, %s, 'human', %s) "
        "ON CONFLICT (agent_id) DO NOTHING",
        (PREFIX + "helper", PROJECT, NODE, now),
    )

    def add_artifact(name: str, ref: str) -> int:
        row = engine.fetchone(
            "INSERT INTO artifacts (task_id, name, phase, kind, content_ref, "
            "created_at, created_by) VALUES (%s, %s, 'intake', 'document', "
            "%s, %s, 'human') RETURNING artifact_id",
            (task_id, name, ref, now),
        )
        return int(row["artifact_id"])

    artifacts = {
        "inline": add_artifact("inline.md", "# Inline\n\nBody text.\n"),
        "big": add_artifact("big.md", "# Big\n" + ("x" * 200_001)),
        "commits": add_artifact(
            "impl-commits", json.dumps(["a" * 40, "b" * 40])
        ),
        "file": add_artifact("readable.md", "readable.md"),
        "traversal": add_artifact("outside.md", "../outside.md"),
        "local_miss": add_artifact("local-miss.md", "not-there.md"),
    }
    return {
        "task_id": task_id,
        "waiting_task_id": waiting["task_id"],
        "cancel_task_id": cancel["task_id"],
        "delivered_task_id": delivered["task_id"],
        "worker": worker,
        "qa_id": int(qa["qa_id"]),
        "decision_id": int(decision["decision_id"]),
        "pending_id": int(pending["pending_id"]),
        "artifacts": artifacts,
        "repo": repo,
    }


def add_other_node_location(engine) -> None:
    engine.execute(
        "INSERT INTO project_locations (project_id, node_id, repo, harness, "
        "created_at, created_by, updated_at, updated_by) "
        "VALUES (%s, %s, %s, 'codex', %s, 'human', %s, 'human') "
        "ON CONFLICT (project_id, node_id) DO UPDATE SET repo = EXCLUDED.repo",
        (PROJECT, OTHER_NODE, "/remote/repo", now_epoch(), now_epoch()),
    )


def remove_other_node_location(engine) -> None:
    engine.execute(
        "DELETE FROM project_locations WHERE project_id = %s AND node_id = %s",
        (PROJECT, OTHER_NODE),
    )


@dataclass
class HttpResult:
    status: int
    headers: list[tuple[str, str]]
    body: bytes

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)

    def header_values(self, name: str) -> list[str]:
        lowered = name.lower()
        return [value for key, value in self.headers if key.lower() == lowered]

    def header(self, name: str) -> str | None:
        values = self.header_values(name)
        return values[0] if values else None


def http_request(
    port: int,
    path: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    host: str | None = None,
    origin: str | None = None,
    content_length: int | None = None,
    timeout: float = 10.0,
) -> HttpResult:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", host if host is not None else f"127.0.0.1:{port}")
        if origin is not None:
            conn.putheader("Origin", origin)
        for key, value in (headers or {}).items():
            conn.putheader(key, value)
        if content_length is not None:
            conn.putheader("Content-Length", str(content_length))
        elif body is not None and "Transfer-Encoding" not in (headers or {}):
            conn.putheader("Content-Length", str(len(body)))
        conn.endheaders()
        if body:
            conn.send(body)
        response = conn.getresponse()
        data = response.read()
        return HttpResult(response.status, list(response.getheaders()), data)
    finally:
        conn.close()


def http_chunked_request(
    port: int,
    path: str,
    chunks: list[bytes],
    *,
    host: str | None = None,
    origin: str | None = None,
    timeout: float = 10.0,
) -> HttpResult:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.putrequest("GET", path, skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", host if host is not None else f"127.0.0.1:{port}")
        if origin is not None:
            conn.putheader("Origin", origin)
        conn.putheader("Transfer-Encoding", "chunked")
        conn.endheaders()
        for chunk in chunks:
            conn.send(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
        conn.send(b"0\r\n\r\n")
        response = conn.getresponse()
        data = response.read()
        return HttpResult(response.status, list(response.getheaders()), data)
    finally:
        conn.close()


@dataclass
class RunningServer:
    app: Any
    port: int
    sock: socket.socket
    server: Any
    thread: threading.Thread

    def close(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)
        try:
            self.sock.close()
        except OSError:
            pass


def start_server(
    app_builder: Callable[[int], Any], *, timeout: float = 10.0
) -> RunningServer:
    import uvicorn

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(32)
    port = int(sock.getsockname()[1])
    app = app_builder(port)
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
        lifespan="off",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(
        target=server.run, kwargs={"sockets": [sock]}, daemon=True
    )
    thread.start()
    deadline = time.monotonic() + timeout
    while not getattr(server, "started", False):
        if not thread.is_alive():
            sock.close()
            raise RuntimeError("uvicorn server thread exited before starting")
        if time.monotonic() > deadline:
            server.should_exit = True
            thread.join(timeout=2)
            sock.close()
            raise RuntimeError("uvicorn server did not start in time")
        time.sleep(0.01)
    return RunningServer(app=app, port=port, sock=sock, server=server, thread=thread)


def build_server(
    tmp_path: Path,
    *,
    engine_factory: Callable[[str], Any] | None = None,
    max_body_bytes: int = 262144,
    clock: Callable[[], int] | None = None,
) -> RunningServer:
    from workflow_app.bff import create_app

    run_dir = tmp_path / "run"
    write_node_id(run_dir)

    def builder(port: int) -> Any:
        return create_app(
            make_config(run_dir, port),
            port=port,
            engine_factory=engine_factory,
            max_body_bytes=max_body_bytes,
            clock=clock or (lambda: 1_766_300_000),
        )

    return start_server(builder)


def error_payload(result: HttpResult) -> dict[str, Any]:
    payload = result.json()
    assert set(payload) == {"error"}
    body = payload["error"]
    assert {"code", "message", "details", "request_id"} <= set(body)
    return body
