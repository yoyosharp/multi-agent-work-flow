"""Route surface, success/404/422/503, node identity, CLI, error mapping."""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.routing import APIRoute  # noqa: E402
from starlette.exceptions import HTTPException as StarletteHTTPException  # noqa: E402
from starlette.requests import Request  # noqa: E402

from bff_test_support import (  # noqa: E402
    NODE,
    PREFIX,
    PROJECT,
    build_server,
    cleanup_test_data,
    error_payload,
    http_request,
    make_config,
    requires_db,
    seed_fixture,
)
from workflow_app.board_views.errors import (  # noqa: E402
    BoardAccessRefused,
    BoardCommandRefused,
    BoardDbUnavailableError,
    BoardNotFoundError,
    StaleSlotError,
)
from workflow_app.bff import create_app, serve_bff  # noqa: E402
from workflow_app.config import Config, load_config  # noqa: E402
from workflow_app.db import connect  # noqa: E402
from workflow_app.pause import set_node_paused  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]
BASE = "/api/board/v1"
REQUEST_ID_RE = re.compile(r"^bff-[0-9a-f]{16}$")

EXPECTED_PATHS = {
    f"{BASE}/bootstrap",
    f"{BASE}/events",
    f"{BASE}/dashboard",
    f"{BASE}/tasks",
    f"{BASE}/tasks/{{task_id}}",
    f"{BASE}/tasks/{{task_id}}/trace",
    f"{BASE}/tasks/{{task_id}}/artifacts/{{artifact_id}}/content",
    f"{BASE}/gates/pending",
    f"{BASE}/summary",
    f"{BASE}/summary.csv",
    f"{BASE}/ledger",
    f"{BASE}/control-summary",
    f"{BASE}/status",
    f"{BASE}/projects",
    f"{BASE}/projects/registration-options",
    f"{BASE}/settings",
    f"{BASE}/helpers",
    f"{BASE}/pending-area",
}

EXPECTED_COMMAND_PATHS = {
    f"{BASE}/tasks/{{task_id}}/slots:submit",
    f"{BASE}/gates:fill-release",
    f"{BASE}/gates/{{decision_id}}/release",
    f"{BASE}/tasks/{{task_id}}/park",
    f"{BASE}/tasks/{{task_id}}/resume",
    f"{BASE}/tasks/{{task_id}}/cancel",
    f"{BASE}/tasks/{{task_id}}/spawn",
    f"{BASE}/pending-area/{{pending_id}}/promote",
    f"{BASE}/pending-area/{{pending_id}}/dismiss",
    f"{BASE}/node/pause",
    f"{BASE}/node/resume",
    f"{BASE}/projects:register",
    f"{BASE}/projects/{{project_id}}/guard:install",
    f"{BASE}/settings/mcp:register",
    f"{BASE}/helpers:bind",
    f"{BASE}/helpers:unbind",
}


def _route_paths(data: dict) -> list[str]:
    task_id = data["task_id"]
    artifacts = data["artifacts"]
    return [
        f"{BASE}/bootstrap",
        f"{BASE}/dashboard",
        f"{BASE}/tasks?project_id={PROJECT}",
        f"{BASE}/tasks/{task_id}",
        f"{BASE}/tasks/{task_id}/trace?limit=2",
        f"{BASE}/tasks/{task_id}/artifacts/{artifacts['inline']}/content",
        f"{BASE}/gates/pending",
        f"{BASE}/summary?days=7",
        f"{BASE}/summary.csv?days=7",
        f"{BASE}/ledger?task_id={task_id}&limit=50",
        f"{BASE}/control-summary",
        f"{BASE}/status",
        f"{BASE}/projects",
        f"{BASE}/projects/registration-options",
        f"{BASE}/settings",
        f"{BASE}/helpers",
        f"{BASE}/pending-area",
    ]


@pytest.fixture(scope="module")
def route_env(tmp_path_factory):
    eng = connect(load_config().db_dsn)
    tmp = tmp_path_factory.mktemp("bff-routes")
    try:
        data = seed_fixture(eng, tmp)
        srv = build_server(tmp)
        try:
            yield {"engine": eng, "data": data, "server": srv, "port": srv.port}
        finally:
            srv.close()
    finally:
        cleanup_test_data(eng)
        eng.close()


def _iter_api_routes(routes):
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
            continue
        inner = getattr(route, "original_router", None)
        if inner is not None:
            yield from _iter_api_routes(inner.routes)


def test_exactly_18_get_and_16_command_routes_and_no_other_verbs(tmp_path):
    app = create_app(make_config(tmp_path, 18899), port=18899)
    board_routes = [
        route
        for route in _iter_api_routes(app.routes)
        if route.path.startswith(BASE)
    ]
    get_paths = {route.path for route in board_routes if "GET" in route.methods}
    post_paths = {route.path for route in board_routes if "POST" in route.methods}
    assert get_paths == EXPECTED_PATHS
    assert post_paths == EXPECTED_COMMAND_PATHS
    assert len(board_routes) == 34
    for route in board_routes:
        assert route.methods in ({"GET"}, {"POST"}), (route.path, route.methods)
    for route in board_routes:
        if route.path in EXPECTED_COMMAND_PATHS:
            assert route.methods == {"POST"}, (route.path, route.methods)
        else:
            assert route.methods == {"GET"}, (route.path, route.methods)
    # Every path appears exactly once (no duplicate GET/POST registrations).
    paths = [route.path for route in board_routes]
    assert len(paths) == len(set(paths))
    events_routes = [
        route
        for route in _iter_api_routes(app.routes)
        if route.path == f"{BASE}/events"
    ]
    assert len(events_routes) == 1
    assert events_routes[0].methods == {"GET"}


@requires_db
def test_all_17_routes_return_200(route_env):
    port = route_env["port"]
    for spec in _route_paths(route_env["data"]):
        result = http_request(port, spec)
        assert result.status == 200, (spec, result.status, result.text[:300])
        assert not [
            key
            for key, _ in result.headers
            if key.lower().startswith("access-control-")
        ]
        if spec.startswith(f"{BASE}/summary.csv"):
            assert result.header("content-type") == "text/csv; charset=utf-8"
            assert result.text.startswith("section,key,value\n")
        else:
            assert isinstance(result.json(), dict)


@requires_db
def test_missing_task_trace_and_artifact_return_404(route_env):
    port = route_env["port"]
    data = route_env["data"]
    paths = [
        f"{BASE}/tasks/{PREFIX}missing",
        f"{BASE}/tasks/{PREFIX}missing/trace",
        f"{BASE}/tasks/{data['task_id']}/artifacts/999999999/content",
        f"{BASE}/tasks/{PREFIX}missing/artifacts/{data['artifacts']['inline']}/content",
    ]
    for path in paths:
        result = http_request(port, path)
        assert result.status == 404, (path, result.status, result.text)
        body = error_payload(result)
        assert body["code"] == "not_found"
        assert REQUEST_ID_RE.match(body["request_id"])


@requires_db
def test_db_down_returns_503_for_all_17_endpoints(tmp_path):
    def fail_engine(_dsn: str):
        raise ConnectionError("simulated central DB down")

    srv = build_server(tmp_path, engine_factory=fail_engine)
    try:
        dummy = {
            "task_id": PREFIX + "main",
            "artifacts": {"inline": 1},
        }
        for spec in _route_paths(dummy):
            result = http_request(srv.port, spec)
            assert result.status == 503, (spec, result.status, result.text[:300])
            assert result.header("content-type") == "application/json"
            body = error_payload(result)
            assert body["code"] == "db_unavailable"
            assert body["message"]
            assert REQUEST_ID_RE.match(body["request_id"])
    finally:
        srv.close()


@requires_db
def test_node_identity_and_pause_propagation(route_env):
    port = route_env["port"]
    eng = route_env["engine"]
    data = route_env["data"]
    set_node_paused(eng, NODE, False, "human")
    try:
        boot = http_request(port, f"{BASE}/bootstrap").json()
        assert boot["node"] == {
            "node_id": NODE,
            "registered": True,
            "paused": False,
        }
        dash = http_request(port, f"{BASE}/dashboard").json()
        assert dash["node_pause"]["node_id"] == NODE
        assert dash["node_pause"]["mode"] == "ready"
        assert dash["node_pause"]["available"] is True
        assert dash["node_pause"]["paused"] is False
        projects = http_request(port, f"{BASE}/projects").json()
        project = next(
            item
            for item in projects["projects"]
            if item["project_id"] == PROJECT
        )
        assert project["on_this_node"] is True
        assert project["repo"] == str(data["repo"])
        assert projects["registration_options"]["node_registered"] is True

        set_node_paused(eng, NODE, True, "human")
        boot = http_request(port, f"{BASE}/bootstrap").json()
        assert boot["node"]["paused"] is True
        dash = http_request(port, f"{BASE}/dashboard").json()
        pause = dash["node_pause"]
        assert pause["paused"] is True
        assert pause["paused_by"] == "human"
        assert isinstance(pause["paused_at"], int)
        assert isinstance(pause["clean"], bool)
        status = http_request(port, f"{BASE}/status").json()
        assert status["node"]["paused"] is True
        paused = next(
            row for row in status["paused_nodes"] if row["node_id"] == NODE
        )
        assert paused["paused_by"] == "human"
        assert isinstance(paused["paused_at"], int)
    finally:
        set_node_paused(eng, NODE, False, "human")


@requires_db
def test_validation_422_and_clamping(route_env):
    port = route_env["port"]
    task_id = route_env["data"]["task_id"]
    cases = [
        (f"{BASE}/tasks?page=0", "page"),
        (f"{BASE}/tasks?page=nope", "page"),
        (f"{BASE}/tasks?per_page=0", "per_page"),
        (f"{BASE}/tasks?per_page=nope", "per_page"),
        (f"{BASE}/summary?days=31", "days"),
        (f"{BASE}/summary.csv?days=31", "days"),
        (f"{BASE}/summary?range=3", "range"),
        (f"{BASE}/ledger?limit=0", "limit"),
        (f"{BASE}/ledger?limit=nope", "limit"),
        (f"{BASE}/tasks/{task_id}/trace?limit=0", "limit"),
        (f"{BASE}/tasks/{task_id}/trace?limit=nope", "limit"),
    ]
    for path, field in cases:
        result = http_request(port, path)
        assert result.status == 422, (path, result.status, result.text)
        body = error_payload(result)
        assert body["code"] == "validation_error"
        fields = body["details"]["fields"]
        assert fields and fields[0]["loc"][-1] == field
        assert fields[0]["msg"] and fields[0]["type"]
        assert REQUEST_ID_RE.match(body["request_id"])

    bad_path = f"{BASE}/tasks/{task_id}/artifacts/not-an-int/content"
    result = http_request(port, bad_path)
    assert result.status == 422
    body = error_payload(result)
    assert body["code"] == "validation_error"
    assert any(
        "artifact_id" in field["loc"]
        for field in body["details"]["fields"]
    )

    clamped = http_request(
        port, f"{BASE}/tasks?project_id={PROJECT}&per_page=1000"
    )
    assert clamped.status == 200
    assert clamped.json()["per_page"] == 100
    assert clamped.json()["page"] == 1
    assert clamped.json()["shown"] <= 100

    for spec in (
        f"{BASE}/summary?days=all",
        f"{BASE}/summary?range=7",
        f"{BASE}/summary.csv?range=7",
        f"{BASE}/ledger?limit=9999",
        f"{BASE}/tasks/{task_id}/trace?limit=9999",
    ):
        result = http_request(port, spec)
        assert result.status == 200, (spec, result.status, result.text[:200])


def test_cli_bff_help_and_non_loopback_refusal(tmp_path):
    env = dict(__import__("os").environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "app" / "src")
    completed = subprocess.run(
        [sys.executable, "-m", "workflow_app.cli", "bff", "--help"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env=env,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert "--port" in completed.stdout
    with pytest.raises(ValueError, match="non-loopback"):
        serve_bff(
            Config(board_host="0.0.0.0", run_dir=str(tmp_path)), port=18888
        )


def _request_for_handler() -> Request:
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/",
            "headers": [],
            "state": {"bff_request_id": "bff-0123456789abcdef"},
        }
    )


def _run_handler(app, exc_type, exc):
    handler = app.exception_handlers[exc_type]
    return asyncio.run(handler(_request_for_handler(), exc))


def test_read_side_error_handlers_map_contract_codes(tmp_path):
    app = create_app(make_config(tmp_path, 18899), port=18899)
    cases = [
        (
            StaleSlotError,
            StaleSlotError("Q3", current_value="new", updated_at=1_766_300_000),
            409,
            "stale_slot",
        ),
        (
            BoardNotFoundError,
            BoardNotFoundError("no such task"),
            404,
            "not_found",
        ),
        (
            BoardAccessRefused,
            BoardAccessRefused("human board only"),
            409,
            "refused",
        ),
        (
            BoardCommandRefused,
            BoardCommandRefused("node is paused"),
            409,
            "refused",
        ),
        (
            BoardDbUnavailableError,
            BoardDbUnavailableError("db down"),
            503,
            "db_unavailable",
        ),
        (
            StarletteHTTPException,
            StarletteHTTPException(404, "missing"),
            404,
            "not_found",
        ),
        (
            StarletteHTTPException,
            StarletteHTTPException(405, "method"),
            405,
            "bad_request",
        ),
        (
            StarletteHTTPException,
            StarletteHTTPException(500, "boom"),
            500,
            "internal_error",
        ),
        (
            Exception,
            ConnectionError("connect refused"),
            503,
            "db_unavailable",
        ),
        (
            Exception,
            ValueError("secret internal detail"),
            500,
            "internal_error",
        ),
    ]
    for exc_type, exc, status, code in cases:
        response = _run_handler(app, exc_type, exc)
        assert response.status_code == status, (exc_type, response.status_code)
        payload = json.loads(response.body)
        body = payload["error"]
        assert body["code"] == code
        assert body["request_id"] == "bff-0123456789abcdef"
        assert "secret internal detail" not in body["message"]

    stale = json.loads(
        _run_handler(
            app,
            StaleSlotError,
            StaleSlotError("Q3", current_value="new", updated_at=1_766_300_000),
        ).body
    )["error"]
    assert stale["details"]["slot_ref"] == "Q3"
    assert stale["details"]["updated_at"] == 1_766_300_000
    refused = json.loads(
        _run_handler(
            app, BoardCommandRefused, BoardCommandRefused("node is paused")
        ).body
    )["error"]
    assert refused["message"] == "node is paused"
