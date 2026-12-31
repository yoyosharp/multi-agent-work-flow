"""Contract-shape coverage for all 17 read endpoints."""

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from bff_test_support import (  # noqa: E402
    NODE,
    PREFIX,
    PROJECT,
    add_other_node_location,
    build_server,
    cleanup_test_data,
    error_payload,
    http_request,
    remove_other_node_location,
    requires_db,
    seed_fixture,
)
from workflow_app import __version__  # noqa: E402
from workflow_app.bff.serialise import epochify  # noqa: E402
from workflow_app.config import load_config  # noqa: E402
from workflow_app.db import connect  # noqa: E402

BASE = "/api/board/v1"
REQUEST_ID_RE = re.compile(r"^bff-[0-9a-f]{16}$")


def _get(port: int, path: str) -> dict:
    result = http_request(port, path)
    assert result.status == 200, (path, result.status, result.text[:400])
    return result.json()


def _assert_epoch_timestamps(value) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if (
                (key.endswith("_at") or key in ("last_heartbeat", "timestamp"))
                and item is not None
            ):
                assert isinstance(item, int), (key, item)
            _assert_epoch_timestamps(item)
    elif isinstance(value, list):
        for item in value:
            _assert_epoch_timestamps(item)


@pytest.fixture(scope="module")
def contract_env(tmp_path_factory):
    eng = connect(load_config().db_dsn)
    tmp = tmp_path_factory.mktemp("bff-contract")
    try:
        data = seed_fixture(eng, tmp)
        srv = build_server(tmp, clock=lambda: 1_766_300_000)
        try:
            yield {
                "engine": eng,
                "data": data,
                "server": srv,
                "port": srv.port,
            }
        finally:
            srv.close()
    finally:
        cleanup_test_data(eng)
        eng.close()


@requires_db
def test_bootstrap_contract_and_csrf_cookie(contract_env):
    port = contract_env["port"]
    result = http_request(port, f"{BASE}/bootstrap")
    assert result.status == 200
    assert result.header("content-type") == "application/json"
    body = result.json()
    assert set(body) == {
        "server_time",
        "node",
        "versions",
        "capabilities",
        "csrf_token",
    }
    assert body["server_time"] == 1_766_300_000
    assert body["node"] == {
        "node_id": NODE,
        "registered": True,
        "paused": False,
    }
    assert set(body["versions"]) == {"app", "db", "mismatch"}
    assert body["versions"]["app"] == __version__
    assert body["versions"]["mismatch"] is False
    assert body["capabilities"] == {
        "tracks": False,
        "shared_artifacts": False,
        "sse": False,
    }
    token = body["csrf_token"]
    assert isinstance(token, str) and len(token) >= 16
    cookie = result.header("set-cookie")
    assert cookie is not None
    assert cookie.startswith(f"board_csrf={token};")
    for part in ("Path=/", "SameSite=Strict", "HttpOnly"):
        assert part in cookie
    assert not [
        key
        for key, _ in result.headers
        if key.lower().startswith("access-control-")
    ]


@requires_db
def test_dashboard_contract(contract_env):
    port = contract_env["port"]
    data = contract_env["data"]
    body = _get(port, f"{BASE}/dashboard")
    assert set(body) == {
        "strip",
        "node_pause",
        "warnings",
        "living_workers",
    }
    assert set(body["strip"]) == {
        "plane_online",
        "living_workers",
        "pending_gates",
        "needs_review",
    }
    assert isinstance(body["strip"]["living_workers"], int)
    assert isinstance(body["strip"]["pending_gates"], int)
    pause = body["node_pause"]
    assert {
        "node_id",
        "mode",
        "available",
        "paused",
        "counts",
        "clean",
        "agents",
    } <= set(pause)
    assert pause["node_id"] == NODE and pause["mode"] == "ready"
    assert set(pause["counts"]) == {"working", "held", "stale"}
    assert any(
        agent["agent_id"] == data["worker"] and agent["state"]
        for agent in pause["agents"]
    )
    worker = next(
        row
        for row in body["living_workers"]
        if row["agent_id"] == data["worker"]
    )
    assert worker["task_id"] == data["task_id"]
    assert worker["area_id"] is None
    assert worker["live"] is True
    assert isinstance(worker["last_heartbeat"], int)
    assert isinstance(body["warnings"], list)
    _assert_epoch_timestamps(body)


@requires_db
def test_tasks_pagination_counts_facets_filters(contract_env):
    port = contract_env["port"]
    data = contract_env["data"]
    default = _get(port, f"{BASE}/tasks?project_id={PROJECT}")
    assert set(default) <= {
        "items",
        "counts",
        "facets",
        "page",
        "per_page",
        "total",
        "shown",
        "filters",
        "living_workers",
        "warnings",
    }
    assert {"items", "counts", "facets", "page", "per_page", "total"} <= set(
        default
    )
    assert default["page"] == 1 and default["per_page"] == 25
    default_ids = [item["task_id"] for item in default["items"]]
    assert data["task_id"] in default_ids
    assert data["waiting_task_id"] in default_ids
    assert data["cancel_task_id"] not in default_ids
    assert data["delivered_task_id"] not in default_ids
    assert default["total"] == 2
    assert default["counts"]["CANCEL"] == 1
    assert default["counts"]["DELIVERED"] == 1
    assert default["counts"]["WAITING_FOR_REVIEW"] == 1
    assert PROJECT in default["facets"]["projects"]
    assert "feature" in default["facets"]["forms"]
    assert "backend" in default["facets"]["area_types"]
    item = next(
        row for row in default["items"] if row["task_id"] == data["task_id"]
    )
    assert item["project_id"] == PROJECT
    assert item["status"] == "PLANNED"
    assert item["goal"] == "test bff main goal"
    assert item["area_type"] == "backend"
    assert item["tracks"] and item["tracks"][0]["implicit"] is True
    assert isinstance(item["last_action_at"], int)
    _assert_epoch_timestamps(default)

    none = _get(
        port, f"{BASE}/tasks?project_id={PROJECT}&status=NONE"
    )
    assert none["items"] == [] and none["total"] == 0

    waiting = _get(
        port,
        f"{BASE}/tasks?project_id={PROJECT}&status=WAITING_FOR_REVIEW",
    )
    assert [row["task_id"] for row in waiting["items"]] == [
        data["waiting_task_id"]
    ]

    both = _get(
        port,
        f"{BASE}/tasks?project_id={PROJECT}&status=PLANNED"
        f"&status=WAITING_FOR_REVIEW",
    )
    assert {row["task_id"] for row in both["items"]} == {
        data["task_id"],
        data["waiting_task_id"],
    }

    cancel = _get(
        port, f"{BASE}/tasks?project_id={PROJECT}&status=CANCEL"
    )
    assert [row["task_id"] for row in cancel["items"]] == [
        data["cancel_task_id"]
    ]

    page = _get(
        port,
        f"{BASE}/tasks?project_id={PROJECT}&per_page=1&page=2",
    )
    assert page["page"] == 2 and page["per_page"] == 1
    assert len(page["items"]) == 1 and page["total"] == 2

    clamped = _get(
        port, f"{BASE}/tasks?project_id={PROJECT}&per_page=1000"
    )
    assert clamped["per_page"] == 100

    search = _get(port, f"{BASE}/tasks?project_id={PROJECT}&q=main")
    assert [row["task_id"] for row in search["items"]] == [data["task_id"]]

    backend = _get(
        port, f"{BASE}/tasks?project_id={PROJECT}&area_type=backend"
    )
    assert backend["total"] == 2
    frontend = _get(
        port, f"{BASE}/tasks?project_id={PROJECT}&area_type=frontend"
    )
    assert frontend["items"] == [] and frontend["total"] == 0


@requires_db
def test_task_detail_contract_slots_artifacts_actions_and_unknown_enum(
    contract_env,
):
    port = contract_env["port"]
    eng = contract_env["engine"]
    data = contract_env["data"]
    body = _get(port, f"{BASE}/tasks/{data['task_id']}")
    required = {
        "task",
        "task_id",
        "project_id",
        "area_id",
        "area_type",
        "tracks",
        "phase_sequence",
        "phases",
        "artifacts",
        "artifact_slots",
        "slots",
        "claims",
        "decisions",
        "reviews",
        "workers",
        "gate_form",
        "spawn",
        "actions",
        "worklog",
        "questions",
        "audit",
        "pending_items",
        "step_id",
    }
    assert required <= set(body)
    assert body["task_id"] == data["task_id"]
    assert body["project_id"] == PROJECT
    assert body["area_id"] == f"{PROJECT}:backend"
    assert body["area_type"] == "backend"
    assert body["step_id"] and body["step_id"] != body["phases"][0]["phase"]
    assert body["tracks"] and body["tracks"][0]["implicit"] is True
    assert body["phase_sequence"] and body["phase_sequence"]["track"]
    assert body["artifacts"] and {
        artifact["artifact_id"] for artifact in body["artifacts"]
    } >= set(data["artifacts"].values())
    q_slot = next(slot for slot in body["slots"] if slot["slot_type"] == "Q")
    assert q_slot["slot_id"] == data["qa_id"]
    assert q_slot["author"] == data["worker"]
    assert q_slot["filled_by"] is None
    assert isinstance(q_slot["attempts"], int)
    assert q_slot["area_id"] == body["area_id"]
    assert any(
        decision["decision_id"] == data["decision_id"]
        for decision in body["decisions"]
    )
    assert body["gate_form"]["mode"] == "human"
    assert body["gate_form"]["gate_name"] == "charter-gate"
    assert body["actions"]["can_park"] is True
    assert body["actions"]["can_spawn"] is False
    assert "spawn" in body["actions"]["refusals"]
    assert isinstance(body["worklog"], list)
    _assert_epoch_timestamps(body)

    try:
        eng.execute(
            "UPDATE tasks SET status = 'FUTURE_STATUS' WHERE task_id = %s",
            (data["waiting_task_id"],),
        )
        future = _get(port, f"{BASE}/tasks/{data['waiting_task_id']}")
        assert future["task"]["status"] == "FUTURE_STATUS"
    finally:
        eng.execute(
            "UPDATE tasks SET status = 'WAITING_FOR_REVIEW' WHERE task_id = %s",
            (data["waiting_task_id"],),
        )


@requires_db
def test_task_trace_cursor_pagination(contract_env):
    port = contract_env["port"]
    data = contract_env["data"]
    first = _get(
        port, f"{BASE}/tasks/{data['task_id']}/trace?limit=2"
    )
    assert set(first) == {"task_id", "events", "next_cursor", "has_more"}
    assert first["task_id"] == data["task_id"]
    assert len(first["events"]) == 2
    assert first["has_more"] is True
    assert first["next_cursor"] == "2"
    for event in first["events"]:
        assert {"kind", "timestamp", "actor", "summary", "detail"} <= set(event)
        assert isinstance(event["timestamp"], int)
    walked = list(first["events"])
    cursor = first["next_cursor"]
    while cursor:
        page = _get(
            port,
            f"{BASE}/tasks/{data['task_id']}/trace?limit=2&cursor={cursor}",
        )
        walked.extend(page["events"])
        cursor = page["next_cursor"] if page["has_more"] else None
    assert len(walked) >= 5
    keys = [(event["kind"], event["source_id"]) for event in walked]
    assert len(keys) == len(set(keys))
    stamps = [event["timestamp"] for event in walked]
    assert stamps == sorted(stamps, reverse=True)


@requires_db
def test_artifact_content_all_modes_and_refusals(contract_env):
    port = contract_env["port"]
    eng = contract_env["engine"]
    data = contract_env["data"]
    task_id = data["task_id"]
    artifacts = data["artifacts"]

    def content(artifact_id: int):
        return http_request(
            port,
            f"{BASE}/tasks/{task_id}/artifacts/{artifact_id}/content",
        )

    inline = content(artifacts["inline"])
    assert inline.status == 200
    body = inline.json()
    assert {
        "artifact_id",
        "name",
        "kind",
        "area_id",
        "phase",
        "content_ref",
        "markdown",
        "mode",
        "items",
        "content_ref_display",
        "inline_length",
        "message",
        "task_id",
    } <= set(body)
    assert body["artifact_id"] == artifacts["inline"]
    assert body["task_id"] == task_id
    assert body["mode"] == "markdown"
    assert body["markdown"].startswith("# Inline")
    assert body["inline_length"] == len("# Inline\n\nBody text.")
    assert body["area_id"] == f"{PROJECT}:backend"

    commits = content(artifacts["commits"]).json()
    assert commits["mode"] == "commit_list"
    assert commits["items"] == ["a" * 40, "b" * 40]

    big = content(artifacts["big"]).json()
    assert big["mode"] == "inline_too_large"
    assert big["inline_length"] > 200_000
    assert "200 KB render cap" in big["message"]

    readable = content(artifacts["file"]).json()
    assert readable["mode"] == "markdown"
    assert "# Readable" in readable["markdown"]

    missing = content(999_999_999)
    assert missing.status == 404
    assert error_payload(missing)["code"] == "not_found"

    traversal = content(artifacts["traversal"])
    assert traversal.status == 409
    body = error_payload(traversal)
    assert body["code"] == "refused"
    assert body["message"] == "artifact body path escapes the registered repo"

    remove_other_node_location(eng)
    local_miss = content(artifacts["local_miss"])
    assert local_miss.status == 409
    body = error_payload(local_miss)
    assert body["code"] == "refused"
    assert body["message"].startswith(
        "The artifact content is not a readable file in this node's repo"
    )

    add_other_node_location(eng)
    try:
        other = content(artifacts["local_miss"])
        assert other.status == 409
        body = error_payload(other)
        assert body["code"] == "refused"
        assert body["message"] == "artifact body is on node test-bff-other-node"
    finally:
        remove_other_node_location(eng)


@requires_db
def test_gates_summary_csv_ledger_control_and_pending_area(contract_env):
    port = contract_env["port"]
    data = contract_env["data"]
    gates = _get(port, f"{BASE}/gates/pending")
    assert set(gates) == {"gates"}
    gate = next(
        row for row in gates["gates"] if row["decision_id"] == data["decision_id"]
    )
    assert {
        "decision_id",
        "task_id",
        "project_id",
        "area_id",
        "area_type",
        "gate",
        "verdict",
        "decided_by",
        "expires_at",
        "created_at",
    } <= set(gate)
    assert gate["task_id"] == data["task_id"]
    assert gate["project_id"] == PROJECT
    assert gate["area_id"] == f"{PROJECT}:backend"
    assert gate["gate"] == "charter-gate"
    assert gate["verdict"] == "proceed"
    assert gate["status"] == "HELD"
    assert isinstance(gate["created_at"], int)

    for days in ("7", "14", "30", "all"):
        summary = _get(port, f"{BASE}/summary?days={days}")
        assert {
            "by_status",
            "total",
            "delivered",
            "delivered_pct",
            "on_stale",
            "gates",
            "workers",
            "token_days",
            "trend",
            "projects",
        } <= set(summary)
        assert isinstance(summary["total"], int)
        assert isinstance(summary["by_status"], dict)
        project = next(
            row
            for row in summary["projects"]
            if row["project_id"] == PROJECT
        )
        assert int(project["total"]) >= 4
    summary_all = _get(port, f"{BASE}/summary?days=all")
    assert len(summary_all["trend"]) == 6
    assert _get(port, f"{BASE}/summary?range=7")["total"] == _get(
        port, f"{BASE}/summary?days=7"
    )["total"]

    csv_result = http_request(port, f"{BASE}/summary.csv?days=all")
    assert csv_result.status == 200
    assert csv_result.header("content-type") == "text/csv; charset=utf-8"
    assert csv_result.text.endswith("\n")
    rows = list(csv.reader(io.StringIO(csv_result.text)))
    assert rows[0] == ["section", "key", "value"]
    assert all(len(row) == 3 for row in rows)
    flat = {tuple(row) for row in rows[1:]}
    assert ("kpi", "total_tasks", str(summary_all["total"])) in flat
    planned = int(summary_all["by_status"].get("PLANNED", 0))
    assert planned >= 1
    assert ("status", "PLANNED", str(planned)) in flat
    assert any(
        row[0] == "project" and row[1] == PROJECT and row[2] == "1/4"
        for row in rows[1:]
    )

    ledger = _get(
        port,
        f"{BASE}/ledger?task_id={data['task_id']}&resolver=worker&limit=50",
    )
    assert {
        "rows",
        "counts",
        "task_filter",
        "resolver_filter",
        "available",
    } <= set(ledger)
    assert ledger["task_filter"] == data["task_id"]
    assert ledger["resolver_filter"] == "worker"
    assert len(ledger["rows"]) == 1
    assert ledger["rows"][0]["resolution"] == "60s"
    assert ledger["rows"][0]["resolved_by"] == "worker"
    assert ledger["counts"]["adopted"] == 1

    control = _get(port, f"{BASE}/control-summary")
    assert {"entries", "available"} <= set(control)
    assert any(entry["task_id"] == data["task_id"] for entry in control["entries"])
    for entry in control["entries"]:
        assert {
            "task_id",
            "status",
            "phase",
            "report_link",
            "purpose",
            "blocker",
            "next_action",
            "acceptance_outcome",
        } <= set(entry)

    pending = _get(port, f"{BASE}/pending-area")
    assert pending["available"] is True
    item = next(
        row for row in pending["items"] if row["pending_id"] == data["pending_id"]
    )
    assert item["project_id"] == PROJECT
    assert item["state"] == "PENDING"
    assert item["body"] == f"{PREFIX}idea"


@requires_db
def test_status_projects_settings_helpers_contract(contract_env):
    port = contract_env["port"]
    data = contract_env["data"]
    status = _get(port, f"{BASE}/status")
    assert {
        "db_reachable",
        "versions",
        "node",
        "paused_nodes",
        "queue",
        "by_status",
        "agents_by_role",
    } <= set(status)
    assert status["db_reachable"] is True
    assert status["node"] == {
        "node_id": NODE,
        "registered": True,
        "paused": False,
    }
    assert set(status["queue"]) == {
        "pending_notices",
        "held_decisions",
        "held_inbox",
        "spawn_alerts",
    }
    assert status["queue"]["pending_notices"] >= 1
    assert status["queue"]["held_decisions"] >= 1
    alert = next(
        row
        for row in status["queue"]["spawn_alerts"]
        if row["task_id"] == data["task_id"]
    )
    assert alert["notice_type"] == "spawn_unavailable"
    assert alert["message"] == "codex binary missing"
    assert status["by_status"] and all("status" in row for row in status["by_status"])
    assert status["agents_by_role"] and all(
        "role" in row for row in status["agents_by_role"]
    )
    _assert_epoch_timestamps(status)

    projects = _get(port, f"{BASE}/projects")
    assert {"node_id", "projects", "registration_options", "helpers"} <= set(
        projects
    )
    assert projects["node_id"] == NODE
    project = next(
        row for row in projects["projects"] if row["project_id"] == PROJECT
    )
    assert project["on_this_node"] is True
    assert project["area_id"] == f"{PROJECT}:backend"
    assert project["area_type"] == "backend"
    assert project["repo"] == str(data["repo"])
    assert project["counts"]["PLANNED"] >= 1
    assert project["pending_gates"] >= 1
    assert project["areas"] and project["areas"][0]["area_id"] == f"{PROJECT}:backend"
    assert projects["registration_options"]["node_registered"] is True

    options = _get(port, f"{BASE}/projects/registration-options")
    assert options["node_id"] == NODE
    assert options["node_registered"] is True
    assert options["area_types"] == ["backend"]
    assert options["harnesses"] == ["claude", "codex"]
    assert any(row["project_id"] == PROJECT for row in options["projects"])

    settings_result = http_request(port, f"{BASE}/settings")
    assert settings_result.status == 200
    assert "123456" not in settings_result.text
    settings = settings_result.json()
    assert settings["tab"] == "general"
    assert settings["general"]["node_id"] == NODE
    assert "***@" in settings["general"]["db_target"]
    mcp_settings = _get(port, f"{BASE}/settings?tab=mcp")
    assert mcp_settings["tab"] == "mcp"
    assert mcp_settings["mcp"] is not None
    assert {
        row["harness"] for row in mcp_settings["mcp"]["harnesses"]
    } == {"claude", "codex"}
    assert "123456" not in json.dumps(mcp_settings)

    helpers = _get(port, f"{BASE}/helpers")
    assert helpers["node_id"] == NODE
    assert any(row["project_id"] == PROJECT for row in helpers["projects"])
    binding = next(
        row
        for row in helpers["bindings"]
        if row["agent_id"] == f"{PREFIX}helper"
    )
    assert binding["pid"] == 992999
    assert binding["role"] == "helper"


def test_epochify_converts_known_keys_and_keeps_unparseable_values():
    payload = {
        "created_at": "2026-12-31T00:00:00Z",
        "last_heartbeat": "1766300000",
        "nested": [
            {
                "timestamp": 1_766_300_000,
                "updated_at": "not-a-timestamp",
                "value": "plain",
            }
        ],
        "count": 3,
        "null_at": None,
    }
    converted = epochify(payload)
    assert isinstance(converted["created_at"], int)
    assert converted["last_heartbeat"] == 1_766_300_000
    assert converted["nested"][0]["timestamp"] == 1_766_300_000
    assert converted["nested"][0]["updated_at"] == "not-a-timestamp"
    assert converted["nested"][0]["value"] == "plain"
    assert converted["count"] == 3
    assert converted["null_at"] is None
