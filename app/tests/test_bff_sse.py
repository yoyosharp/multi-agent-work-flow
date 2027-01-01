"""SSE /api/board/v1/events — contract §5 shape, heartbeat, 503, disconnect."""

from __future__ import annotations

import http.client
import json
import socket
import time

import pytest

pytest.importorskip("fastapi")

from bff_test_support import (  # noqa: E402
    cleanup_test_data,
    error_payload,
    http_request,
    requires_db,
    seed_fixture,
    start_server,
    make_config,
    write_node_id,
)
from workflow_app.bff import create_app  # noqa: E402
from workflow_app.bff.sse import (  # noqa: E402
    compute_markers,
    diff_scopes,
    invalidate_event,
)
from workflow_app.config import load_config  # noqa: E402
from workflow_app.db import connect  # noqa: E402

BASE = "/api/board/v1"


def _read_until(conn: http.client.HTTPConnection, needle: bytes, timeout: float = 5.0) -> bytes:
    deadline = time.monotonic() + timeout
    chunks = b""
    conn.sock.settimeout(0.2)
    while needle not in chunks and time.monotonic() < deadline:
        try:
            piece = conn.sock.recv(4096)
        except socket.timeout:
            continue
        if not piece:
            break
        chunks += piece
    return chunks


@pytest.fixture(scope="module")
def sse_env(tmp_path_factory):
    eng = connect(load_config().db_dsn)
    tmp = tmp_path_factory.mktemp("bff-sse")
    try:
        seed_fixture(eng, tmp)
        run = tmp / "run"
        write_node_id(run)

        def builder(port: int):
            return create_app(
                make_config(run, port),
                port=port,
                sse_poll_seconds=0.05,
                sse_heartbeat_seconds=0.3,
                clock=lambda: 1_766_300_000,
            )

        srv = start_server(builder)
        try:
            yield {"server": srv, "engine": eng, "data": {}}
        finally:
            srv.close()
    finally:
        cleanup_test_data(eng)
        eng.close()


def test_invalidate_event_shape_and_diff():
    text = invalidate_event(["dashboard", "task:T-1"], "db_poll", 1766300000)
    assert text.startswith("event: board.invalidate\n")
    assert text.endswith("\n\n")
    payload = json.loads(text.split("data: ", 1)[1].strip())
    assert payload == {
        "scopes": ["dashboard", "task:T-1"],
        "reason": "db_poll",
        "at": 1766300000,
    }
    assert diff_scopes({"a": "1", "b": "1"}, {"a": "2", "b": "1"}) == ["a"]
    assert diff_scopes({"a": "1"}, {"a": "1", "b": "2"}) == ["b"]


@requires_db
def test_events_stream_headers_and_heartbeat(sse_env):
    port = sse_env["server"].port
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest("GET", f"{BASE}/events", skip_host=True)
        conn.putheader("Host", f"127.0.0.1:{port}")
        conn.endheaders()
        response = conn.getresponse()
        assert response.status == 200
        assert response.getheader("content-type", "").startswith("text/event-stream")
        assert response.getheader("cache-control") == "no-cache"
        body = _read_until(conn, b": keepalive", timeout=4.0)
        assert b": keepalive" in body
    finally:
        conn.close()


@requires_db
def test_events_emit_invalidate_when_db_changes(sse_env):
    port = sse_env["server"].port
    eng = sse_env["engine"]
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.putrequest("GET", f"{BASE}/events", skip_host=True)
        conn.putheader("Host", f"127.0.0.1:{port}")
        conn.endheaders()
        response = conn.getresponse()
        assert response.status == 200
        # Gây đổi marker: cập nhật updated_at của một project.
        eng.execute(
            "UPDATE projects SET updated_at = updated_at + 5 "
            "WHERE project_id = %s",
            ("test-bff-project",),
        )
        body = _read_until(conn, b"board.invalidate", timeout=5.0)
        assert b"event: board.invalidate" in body
        data_line = [
            line
            for line in body.split(b"\n")
            if line.startswith(b"data: ")
        ][-1]
        payload = json.loads(data_line[len(b"data: "):])
        assert "projects" in payload["scopes"]
        assert payload["reason"] == "db_poll"
        assert isinstance(payload["at"], int)
    finally:
        conn.close()


@requires_db
def test_events_disconnect_does_not_hang_server(sse_env):
    port = sse_env["server"].port
    sock = socket.create_connection(("127.0.0.1", port), timeout=5)
    sock.sendall(
        f"GET {BASE}/events HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n".encode()
    )
    first = sock.recv(200)
    assert b"200 OK" in first
    sock.close()
    time.sleep(0.3)
    result = http_request(port, f"{BASE}/bootstrap")
    assert result.status == 200


def test_event_stream_keepalive_not_starved_by_continuous_churn():
    """Churn mỗi vòng poll không được đẩy keepalive ra vô hạn (INFO review 528)."""
    import asyncio

    from workflow_app.bff import sse as sse_mod

    class _Engine:
        def close(self) -> None:
            pass

    counter = {"n": 0}

    def fake_open(engine_factory, dsn):
        counter["n"] += 1
        return {"dashboard": f"v{counter['n']}"}

    async def fake_sleep(_seconds: float) -> None:
        pass

    async def scenario() -> list[str]:
        orig_sleep = sse_mod.asyncio.sleep
        orig_open = sse_mod.open_snapshot
        sse_mod.asyncio.sleep = fake_sleep
        sse_mod.open_snapshot = fake_open
        try:
            stream = sse_mod.event_stream(
                lambda dsn: _Engine(),
                "dsn",
                {"dashboard": "v0"},
                poll_seconds=0.01,
                heartbeat_seconds=0.0,
            )
            items = [await stream.__anext__() for _ in range(4)]
            await stream.aclose()
            return items
        finally:
            sse_mod.asyncio.sleep = orig_sleep
            sse_mod.open_snapshot = orig_open

    items = asyncio.run(scenario())
    # heartbeat_seconds=0 => mỗi vòng churn vẫn kèm keepalive, không bị đói
    assert items[0].startswith("event: board.invalidate")
    assert items[1] == ": keepalive\n\n"
    assert items[2].startswith("event: board.invalidate")
    assert items[3] == ": keepalive\n\n"


@requires_db
def test_events_db_down_returns_503_json_before_first_byte(tmp_path):
    run = tmp_path / "run"
    write_node_id(run)
    from workflow_app.config import Config

    def builder(port: int):
        cfg = Config(
            db_dsn="postgresql://nobody:nopass@127.0.0.1:1/none",
            board_port=port,
            board_host="127.0.0.1",
            run_dir=str(run),
            harness="codex",
        )
        return create_app(cfg, port=port, sse_poll_seconds=0.05)

    srv = start_server(builder)
    try:
        result = http_request(srv.port, f"{BASE}/events")
        assert result.status == 503
        body = error_payload(result)
        assert body["code"] == "db_unavailable"
        assert result.header("content-type") == "application/json"
    finally:
        srv.close()


@requires_db
def test_bootstrap_capabilities_sse_true(sse_env):
    port = sse_env["server"].port
    result = http_request(port, f"{BASE}/bootstrap")
    assert result.status == 200
    assert result.json()["capabilities"]["sse"] is True


@requires_db
def test_compute_markers_read_only_and_covers_scopes(sse_env):
    markers = compute_markers(sse_env["engine"])
    for scope in (
        "dashboard",
        "tasks",
        "gates",
        "summary",
        "status",
        "projects",
        "settings",
        "helpers",
        "pending",
        "ledger",
    ):
        assert scope in markers, scope