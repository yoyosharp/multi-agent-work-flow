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


def test_openapi_has_exactly_17_get_paths_and_error_responses():
    schema = build_openapi()
    assert schema["openapi"].startswith("3.")
    assert set(schema["paths"]) == EXPECTED_PATHS
    assert len(schema["paths"]) == 17
    for path, item in schema["paths"].items():
        assert set(item) == {"get"}, (path, set(item))
        operation = item["get"]
        assert operation["operationId"]
        responses = operation["responses"]
        assert "200" in responses
        for code in ("400", "403", "404", "409", "413", "422", "503"):
            assert code in responses, (path, code)
            content = responses[code]["content"]["application/json"]
            assert content["schema"]["$ref"].endswith(
                "/ErrorResponse"
            ), (path, code, content)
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


def test_ts_client_has_base_path_error_class_and_all_17_methods():
    text = (REPO_ROOT / CLIENT_RELPATH).read_text(encoding="utf-8")
    assert text.startswith("// AUTO-GENERATED by")
    assert 'export const BOARD_V1_BASE = "/api/board/v1";' in text
    assert "export class BoardV1Error" in text
    assert "export class BoardV1Client" in text
    assert "requestText" in text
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
    ):
        assert path in text, path
