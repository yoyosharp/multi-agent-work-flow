"""OpenAPI + committed TypeScript client drift and field-parity tests."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from workflow_app.bff.client_gen import (  # noqa: E402
    CLIENT_RELPATH,
    OPENAPI_RELPATH,
    build_openapi,
    openapi_text,
    render_client,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
BASE = "/api/board/v1"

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

EXPECTED_COMPONENT_FIELDS = {
    "ErrorResponse": {"error"},
    "ErrorDetail": {"code", "message", "details", "request_id"},
    "BootstrapResponse": {
        "server_time",
        "node",
        "versions",
        "capabilities",
        "csrf_token",
    },
    "BootstrapNode": {"node_id", "registered", "paused"},
    "BootstrapVersions": {"app", "db", "mismatch"},
    "BootstrapCapabilities": {"tracks", "shared_artifacts", "sse"},
    "DashboardResponse": {
        "strip",
        "node_pause",
        "warnings",
        "living_workers",
    },
    "TaskListResponse": {
        "items",
        "counts",
        "facets",
        "page",
        "per_page",
        "total",
    },
    "TaskDetailResponse": {
        "task",
        "task_id",
        "project_id",
        "area_id",
        "tracks",
        "phase_sequence",
        "phases",
        "artifacts",
        "slots",
        "actions",
    },
    "TraceResponse": {"task_id", "events", "next_cursor", "has_more"},
    "ArtifactContentResponse": {
        "artifact_id",
        "name",
        "kind",
        "area_id",
        "phase",
        "content_ref",
        "markdown",
    },
    "GatesResponse": {"gates"},
    "SummaryResponse": {
        "by_status",
        "total",
        "delivered",
        "delivered_pct",
        "trend",
        "projects",
    },
    "LedgerResponse": {
        "rows",
        "counts",
        "task_filter",
        "resolver_filter",
        "available",
    },
    "ControlSummaryResponse": {"entries"},
    "StatusResponse": {
        "db_reachable",
        "versions",
        "node",
        "paused_nodes",
        "queue",
        "by_status",
        "agents_by_role",
    },
    "ProjectsResponse": {
        "node_id",
        "projects",
        "registration_options",
        "helpers",
    },
    "RegistrationOptions": {
        "node_id",
        "node_registered",
        "area_types",
        "harnesses",
        "projects",
    },
    "SettingsResponse": {"tab", "general", "mcp"},
    "HelpersResponse": {"bindings", "projects", "node_id"},
    "PendingAreaResponse": {"items", "available"},
}

EXPECTED_CLIENT_METHODS = [
    "bootstrap",
    "getDashboard",
    "listTasks",
    "getTask",
    "getArtifactContent",
    "getTaskTrace",
    "getPendingGates",
    "getSummary",
    "getSummaryCsv",
    "getLedger",
    "getControlSummary",
    "getStatus",
    "getProjects",
    "getRegistrationOptions",
    "getSettings",
    "getHelpers",
    "getPendingArea",
    "getEvents",
    "submitSlots",
    "fillReleaseGate",
    "releaseGateDecision",
    "parkTask",
    "resumeTask",
    "cancelTask",
    "spawnTaskWorker",
    "promotePendingItem",
    "dismissPendingItem",
    "pauseNode",
    "resumeNode",
    "registerProject",
    "guardInstall",
    "mcpRegister",
    "bindHelper",
    "unbindHelper",
]


def test_client_gen_check_passes_from_repo_root():
    env = dict(__import__("os").environ)
    env["PYTHONPATH"] = str(REPO_ROOT / "app" / "src")
    completed = subprocess.run(
        [sys.executable, "-m", "workflow_app.bff.client_gen", "--check"],
        capture_output=True,
        text=True,
        cwd=REPO_ROOT,
        env=env,
        timeout=60,
    )
    assert completed.returncode == 0, completed.stderr
    assert "no drift" in completed.stdout


def test_committed_openapi_and_client_equal_generated_output():
    schema = build_openapi()
    openapi_path = REPO_ROOT / OPENAPI_RELPATH
    client_path = REPO_ROOT / CLIENT_RELPATH
    assert openapi_path.is_file() and client_path.is_file()
    assert openapi_path.read_text(encoding="utf-8") == openapi_text(schema)
    assert client_path.read_text(encoding="utf-8") == render_client(schema)
    check_openapi = json.loads(openapi_path.read_text(encoding="utf-8"))
    assert check_openapi == schema


def test_openapi_has_exactly_18_get_and_16_post_paths_and_error_responses():
    schema = build_openapi()
    assert schema["openapi"].startswith("3.")
    assert set(schema["paths"]) == EXPECTED_PATHS | EXPECTED_COMMAND_PATHS
    assert len(schema["paths"]) == 34
    for path, item in schema["paths"].items():
        expected_method = "post" if path in EXPECTED_COMMAND_PATHS else "get"
        assert set(item) == {expected_method}, (path, set(item))
        operation = item[expected_method]
        assert operation["operationId"]
        responses = operation["responses"]
        assert "200" in responses
        for code in ("400", "403", "404", "409", "413", "422", "503"):
            assert code in responses, (path, code)
            content = responses[code]["content"]["application/json"]
            assert content["schema"]["$ref"].endswith(
                "/ErrorResponse"
            ), (path, code, content)
        if expected_method == "post":
            assert "requestBody" in operation, path
    csv_operation = schema["paths"][f"{BASE}/summary.csv"]["get"]
    csv_content = csv_operation["responses"]["200"]["content"]
    assert any(media.startswith("text/csv") for media in csv_content)

    components = schema["components"]["schemas"]
    assert len(components) >= 50
    for name, required_fields in EXPECTED_COMPONENT_FIELDS.items():
        assert name in components, name
        properties = set(components[name].get("properties", {}))
        assert required_fields <= properties, (
            name,
            required_fields - properties,
        )


def test_ts_client_has_base_path_error_class_and_all_34_methods():
    text = (REPO_ROOT / CLIENT_RELPATH).read_text(encoding="utf-8")
    assert text.startswith("// AUTO-GENERATED by")
    assert 'export const BOARD_V1_BASE = "/api/board/v1";' in text
    assert "export class BoardV1Error" in text
    assert "export class BoardV1Client" in text
    assert "requestText" in text
    assert "requestCommand" in text
    assert "X-Board-CSRF" in text
    assert "Idempotency-Key" in text
    assert "setCsrfToken" in text
    for method in EXPECTED_CLIENT_METHODS:
        assert f"async {method}(" in text, method
    for path in (
        '"/bootstrap"',
        '"/dashboard"',
        '"/tasks"',
        '"/gates/pending"',
        '"/summary"',
        '"/summary.csv"',
        '"/ledger"',
        '"/control-summary"',
        '"/status"',
        '"/projects"',
        '"/projects/registration-options"',
        '"/settings"',
        '"/helpers"',
        '"/pending-area"',
        '"/events"',
        '/tasks/${encodeURIComponent(taskId)}/slots:submit`',
        '/gates:fill-release`',
        '/gates/${encodeURIComponent(decisionId)}/release`',
        '/tasks/${encodeURIComponent(taskId)}/park`',
        '/tasks/${encodeURIComponent(taskId)}/resume`',
        '/tasks/${encodeURIComponent(taskId)}/cancel`',
        '/tasks/${encodeURIComponent(taskId)}/spawn`',
        '/pending-area/${encodeURIComponent(pendingId)}/promote`',
        '/pending-area/${encodeURIComponent(pendingId)}/dismiss`',
        '/node/pause`',
        '/node/resume`',
    ):
        assert path in text, path


# --- Step 0: runtime query parameters declared in OpenAPI + typed TS ---

EXPECTED_QUERY_PARAMS = {
    "/api/board/v1/tasks": {
        "page": "integer",
        "per_page": "integer",
        "status": "array",
        "form_id": "string",
        "project_id": "string",
        "area_type": "string",
        "q": "string",
    },
    "/api/board/v1/tasks/{task_id}/trace": {
        "cursor": "string",
        "limit": "integer",
    },
    "/api/board/v1/summary": {"days": "string", "range": "string"},
    "/api/board/v1/summary.csv": {"days": "string", "range": "string"},
    "/api/board/v1/ledger": {
        "task_id": "string",
        "resolver": "string",
        "limit": "integer",
    },
    "/api/board/v1/settings": {"tab": "string"},
}


def test_openapi_declares_runtime_query_params_for_step0():
    schema = build_openapi()
    for path, expected in EXPECTED_QUERY_PARAMS.items():
        params = schema["paths"][path]["get"].get("parameters", [])
        query = {
            p["name"]: p["schema"]
            for p in params
            if p.get("in") == "query"
        }
        assert set(query) == set(expected), (path, sorted(query))
        for name, kind in expected.items():
            assert query[name].get("type") == kind, (path, name, query[name])
    status_param = next(
        p
        for p in schema["paths"]["/api/board/v1/tasks"]["get"]["parameters"]
        if p["name"] == "status"
    )
    assert status_param.get("style") == "form"
    assert status_param.get("explode") is True
    assert status_param["schema"]["items"] == {"type": "string"}
    for path in ("/api/board/v1/summary", "/api/board/v1/summary.csv"):
        days = next(
            p
            for p in schema["paths"][path]["get"]["parameters"]
            if p["name"] == "days"
        )
        assert days["schema"]["enum"] == ["7", "14", "30", "all"]


def test_ts_client_has_typed_params_interfaces_and_events_helper():
    text = (REPO_ROOT / CLIENT_RELPATH).read_text(encoding="utf-8")
    assert "export interface ListTasksParams extends QueryParams" in text
    assert "status?: Array<string>;" in text
    assert "page?: number;" in text
    assert "export interface GetTaskTraceParams extends QueryParams" in text
    assert "export interface GetSummaryParams extends QueryParams" in text
    assert "export interface GetSummaryCsvParams extends QueryParams" in text
    assert "export interface GetLedgerParams extends QueryParams" in text
    assert "export interface GetSettingsParams extends QueryParams" in text
    assert "params?: ListTasksParams" in text
    assert "params?: GetTaskTraceParams" in text
    assert "params?: GetSummaryParams" in text
    assert "params?: GetLedgerParams" in text
    assert "params?: GetSettingsParams" in text
    assert 'export const BOARD_V1_EVENTS_PATH = BOARD_V1_BASE + "/events";' in text
    assert "export function boardV1EventsUrl(): string" in text


def _interface_block(text: str, name: str) -> str:
    start = text.index(f"export interface {name} extends QueryParams {{")
    end = text.index("}", start)
    return text[start:end]


def test_ts_params_interfaces_include_query_task_id_and_skip_path_params():
    text = (REPO_ROOT / CLIENT_RELPATH).read_text(encoding="utf-8")
    ledger = _interface_block(text, "GetLedgerParams")
    assert "task_id?: string;" in ledger
    assert "resolver?: string;" in ledger
    assert "limit?: number;" in ledger
    trace = _interface_block(text, "GetTaskTraceParams")
    assert "task_id" not in trace
    assert "cursor?: string;" in trace
    assert "limit?: number;" in trace
