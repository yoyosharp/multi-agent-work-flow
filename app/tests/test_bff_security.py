"""Security boundary tests: Host/Origin allowlists, body cap, no CORS."""

from __future__ import annotations

import re

import pytest

pytest.importorskip("fastapi")

from bff_test_support import (  # noqa: E402
    build_server,
    cleanup_test_data,
    error_payload,
    http_chunked_request,
    http_request,
    requires_db,
    seed_fixture,
)
from workflow_app.config import load_config  # noqa: E402
from workflow_app.db import connect  # noqa: E402

BASE = "/api/board/v1"
REQUEST_ID_RE = re.compile(r"^bff-[0-9a-f]{16}$")


@pytest.fixture(scope="module")
def security_env(tmp_path_factory):
    eng = connect(load_config().db_dsn)
    tmp = tmp_path_factory.mktemp("bff-security")
    try:
        seed_fixture(eng, tmp)
        srv = build_server(tmp)
        try:
            yield srv
        finally:
            srv.close()
    finally:
        cleanup_test_data(eng)
        eng.close()


def _assert_error(result, status: int, code: str) -> dict:
    assert result.status == status, (result.status, result.text[:300])
    body = error_payload(result)
    assert body["code"] == code
    assert body["message"]
    assert isinstance(body["details"], dict)
    assert REQUEST_ID_RE.match(body["request_id"])
    assert result.header("content-type") == "application/json"
    assert result.header("cache-control") == "no-store"
    return body


@requires_db
def test_host_allowlist_accepts_loopback_configured_port(security_env):
    port = security_env.port
    for host in (
        f"127.0.0.1:{port}",
        f"localhost:{port}",
        f"LOCALHOST:{port}",
    ):
        result = http_request(port, f"{BASE}/bootstrap", host=host)
        assert result.status == 200, (host, result.status, result.text[:200])


@requires_db
def test_host_allowlist_refuses_bad_host_or_port(security_env):
    port = security_env.port
    for host in (
        "127.0.0.1",
        f"127.0.0.1:{port + 1}",
        f"evil.example:{port}",
        f"127.0.0.1.evil:{port}",
        f"localhost.evil:{port}",
    ):
        result = http_request(port, f"{BASE}/bootstrap", host=host)
        body = _assert_error(result, 403, "host_refused")
        assert body["details"] == {}


@requires_db
def test_origin_check_accepts_same_origin_and_refuses_others(security_env):
    port = security_env.port
    path = f"{BASE}/bootstrap"
    assert http_request(port, path).status == 200
    for origin in (
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        f"HTTP://LOCALHOST:{port}",
    ):
        assert http_request(port, path, origin=origin).status == 200
    for origin in (
        f"https://127.0.0.1:{port}",
        f"http://127.0.0.1:{port + 1}",
        "http://evil.example",
        "null",
    ):
        result = http_request(port, path, origin=origin)
        _assert_error(result, 403, "origin_refused")


@requires_db
def test_request_body_cap_content_length_chunked_and_exact_limit(security_env):
    port = security_env.port
    path = f"{BASE}/bootstrap"

    declared = http_request(port, path, content_length=262_145)
    _assert_error(declared, 413, "bad_request")

    exact = http_request(port, path, body=b"x" * 262_144)
    assert exact.status == 200

    chunked_over = http_chunked_request(
        port, path, [b"x" * 200_000, b"x" * 62_145]
    )
    _assert_error(chunked_over, 413, "bad_request")

    chunked_exact = http_chunked_request(
        port, path, [b"x" * 200_000, b"x" * 62_144]
    )
    assert chunked_exact.status == 200


@requires_db
def test_no_cors_headers_on_success_error_or_options(security_env):
    port = security_env.port
    path = f"{BASE}/bootstrap"
    results = [
        http_request(port, path, origin=f"http://127.0.0.1:{port}"),
        http_request(port, path, host=f"evil.example:{port}"),
        http_request(
            port,
            path,
            method="OPTIONS",
            origin=f"http://127.0.0.1:{port}",
            headers={"Access-Control-Request-Method": "GET"},
        ),
    ]
    assert results[0].status == 200
    assert results[1].status == 403
    assert results[2].status == 405
    assert error_payload(results[2])["code"] == "bad_request"
    for result in results:
        assert not [
            key
            for key, _ in result.headers
            if key.lower().startswith("access-control-")
        ]


@requires_db
def test_csrf_cookie_and_unique_request_ids(security_env):
    port = security_env.port
    first = http_request(port, f"{BASE}/bootstrap")
    second = http_request(port, f"{BASE}/bootstrap")
    assert first.status == 200 and second.status == 200
    body = first.json()
    token = body["csrf_token"]
    cookie = first.header("set-cookie")
    assert cookie is not None
    assert cookie.startswith(f"board_csrf={token};")
    assert "Path=/" in cookie
    assert "SameSite=Strict" in cookie
    assert "HttpOnly" in cookie
    assert second.json()["csrf_token"] == token

    bad1 = http_request(port, f"{BASE}/bootstrap", host=f"evil.example:{port}")
    bad2 = http_request(port, f"{BASE}/bootstrap", host=f"evil.example:{port}")
    err1 = _assert_error(bad1, 403, "host_refused")
    err2 = _assert_error(bad2, 403, "host_refused")
    assert err1["request_id"] != err2["request_id"]
    assert set(bad1.json()) == {"error"}
    assert set(err1) == {"code", "message", "details", "request_id"}
