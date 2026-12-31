"""Phase 1 board_views view-model tests.

Pure tests cover explicit caller enforcement, area-ready DTOs, query
filters, redaction, and the no-HTML / no-web-framework boundary. DB-backed
tests exercise every extracted view-model surface against the scratch
selftest database.
"""

from __future__ import annotations

import inspect
import json
import re
from pathlib import Path

import pytest

from workflow_app import board_views as bv
from workflow_app.board_views import dashboard as dashmod
from workflow_app.board_views import projects as projmod
from workflow_app.board_views import settings as setmod
from workflow_app.board_views import summary as summod
from workflow_app.board_views import tasks as taskmod
from workflow_app.config import Config, load_config
from workflow_app.db import connect, now_epoch
from workflow_app.decisiveness import record_resolution
from workflow_app.human import fill_decision
from workflow_app.pause import set_node_paused
from workflow_app.pending import add_pending as pending_add
from workflow_app.pending import decide_pending as pending_decide
from workflow_app.plane import create_task
from workflow_app.roles import declare_role
from workflow_app.stale import park_task as stale_park_task
from workflow_app.worker import ask_qa

PROJECT = "test-bv-project"
NODE = "test-bv-node"
PREFIX = "test-bv-"

BUILDER_NAMES = [
    "build_dashboard",
    "build_migration_warnings",
    "build_gates",
    "build_pending_area",
    "build_node_pause",
    "build_ledger",
    "build_control_summary",
    "build_status",
    "build_status_strip",
    "build_task_list",
    "build_task_detail",
    "build_task_trace",
    "build_artifact_content",
    "build_phase_sequence",
    "build_summary",
    "build_summary_csv",
    "build_projects",
    "build_registration_options",
    "build_helpers",
    "build_guard_install",
    "build_settings",
    "build_general_info",
    "build_mcp_registration",
    "build_slots",
]

QUERY_HELPER_NAMES = [
    "living_workers",
    "stale_after_minutes",
    "migration_warnings",
    "load_form_definition",
    "phase_names_for",
    "load_task_row",
    "load_claims",
    "load_decisions",
    "load_reviews",
    "load_artifacts",
]

COMMAND_NAMES = [
    "submit_slots",
    "fill_gate",
    "release_gate",
    "park_task",
    "resume_task",
    "cancel_task",
    "spawn_worker",
    "deregister_agent",
    "add_pending",
    "decide_pending",
    "set_node_pause",
    "pause_node",
    "resume_node",
    "node_pause",
    "bind_helper",
    "unbind_helper",
]


class _ExplodingEngine:
    """Any attribute access means a caller was never enforced."""

    touched = False

    def __getattr__(self, name: str):
        self.touched = True
        raise AssertionError(f"engine touched before caller check: {name}")


def test_every_builder_and_command_takes_explicit_caller():
    for name in BUILDER_NAMES + QUERY_HELPER_NAMES + COMMAND_NAMES:
        fn = getattr(bv, name)
        params = inspect.signature(fn).parameters
        assert "caller" in params, f"{name} is missing an explicit caller parameter"


def test_every_exported_engine_reader_takes_explicit_caller():
    for name in bv.__all__:
        fn = getattr(bv, name)
        if not inspect.isfunction(fn):
            continue
        params = inspect.signature(fn).parameters
        if "engine" not in params:
            continue
        assert "caller" in params, (
            f"{name} reads from the engine without an explicit caller guard"
        )


def test_declared_agent_and_missing_caller_refused_without_engine_access():
    engine = _ExplodingEngine()
    config = Config(run_dir=".")
    cases = [
        ("build_dashboard", lambda c: bv.build_dashboard(engine, c)),
        ("build_migration_warnings", lambda c: bv.build_migration_warnings(engine, c)),
        ("build_gates", lambda c: bv.build_gates(engine, c)),
        ("build_pending_area", lambda c: bv.build_pending_area(engine, c)),
        ("build_node_pause", lambda c: bv.build_node_pause(engine, c)),
        ("build_ledger", lambda c: bv.build_ledger(engine, c)),
        ("build_control_summary", lambda c: bv.build_control_summary(engine, c)),
        ("build_status", lambda c: bv.build_status(engine, c)),
        ("build_status_strip", lambda c: bv.build_status_strip(engine, c)),
        ("build_task_list", lambda c: bv.build_task_list(engine, c)),
        ("build_task_detail", lambda c: bv.build_task_detail(engine, c, "t")),
        ("build_task_trace", lambda c: bv.build_task_trace(engine, c, "t")),
        ("build_artifact_content", lambda c: bv.build_artifact_content(engine, c, "t", 1)),
        ("build_phase_sequence", lambda c: bv.build_phase_sequence(engine, c, {"task_id": "t"})),
        ("build_summary", lambda c: bv.build_summary(engine, c)),
        ("build_summary_csv", lambda c: bv.build_summary_csv(engine, c)),
        ("build_projects", lambda c: bv.build_projects(engine, c)),
        ("build_registration_options", lambda c: bv.build_registration_options(engine, c)),
        ("build_helpers", lambda c: bv.build_helpers(engine, c)),
        ("build_guard_install", lambda c: bv.build_guard_install(engine, c)),
        ("build_settings", lambda c: bv.build_settings(engine, c, config)),
        ("build_general_info", lambda c: bv.build_general_info(engine, c, config)),
        ("build_mcp_registration", lambda c: bv.build_mcp_registration(c)),
        ("build_slots", lambda c: bv.build_slots(engine, c, {"task_id": "t"})),
        ("living_workers", lambda c: bv.living_workers(engine, c)),
        ("stale_after_minutes", lambda c: bv.stale_after_minutes(engine, c)),
        ("migration_warnings", lambda c: bv.migration_warnings(engine, c)),
        ("load_form_definition", lambda c: bv.load_form_definition(engine, c, "feature", 1)),
        ("phase_names_for", lambda c: bv.phase_names_for(engine, c, "feature", 1)),
        ("load_task_row", lambda c: bv.load_task_row(engine, c, "t")),
        ("load_claims", lambda c: bv.load_claims(engine, c, "t")),
        ("load_decisions", lambda c: bv.load_decisions(engine, c, "t")),
        ("load_reviews", lambda c: bv.load_reviews(engine, c, "t")),
        ("load_artifacts", lambda c: bv.load_artifacts(engine, c, "t")),
        ("submit_slots", lambda c: bv.submit_slots(engine, c, bv.SlotSubmitInput(task_id="t"))),
        ("fill_gate", lambda c: bv.fill_gate(engine, c, bv.GateFillInput(task_id="t", gate="g", verdict="v"))),
        ("release_gate", lambda c: bv.release_gate(engine, c, bv.GateReleaseInput(decision_id=1))),
        ("park_task", lambda c: bv.park_task(engine, c, bv.TaskIdInput(task_id="t"))),
        ("resume_task", lambda c: bv.resume_task(engine, c, bv.TaskIdInput(task_id="t"))),
        ("cancel_task", lambda c: bv.cancel_task(engine, c, bv.CancelTaskInput(task_id="t"))),
        ("spawn_worker", lambda c: bv.spawn_worker(engine, c, bv.SpawnWorkerInput(task_id="t", phase="p"))),
        ("deregister_agent", lambda c: bv.deregister_agent(engine, c, bv.DeregisterAgentInput(agent_id="a"))),
        ("add_pending", lambda c: bv.add_pending(engine, c, bv.PendingAddInput(body="x"))),
        ("decide_pending", lambda c: bv.decide_pending(engine, c, bv.PendingDecideInput(pending_id=1, decision="hold"))),
        ("set_node_pause", lambda c: bv.set_node_pause(engine, c, bv.NodePauseInput(paused=True, node_id="n"))),
        ("pause_node", lambda c: bv.pause_node(engine, c)),
        ("resume_node", lambda c: bv.resume_node(engine, c)),
        ("node_pause", lambda c: bv.node_pause(engine, c, bv.NodePauseInput(paused=False, node_id="n"))),
        ("bind_helper", lambda c: bv.bind_helper(engine, c, bv.HelperBindInput(pid=1, harness="codex", project_id="p"))),
        ("unbind_helper", lambda c: bv.unbind_helper(engine, c, bv.HelperUnbindInput(pid=1))),
    ]
    for name, call in cases:
        with pytest.raises(bv.BoardAccessRefused):
            call(bv.declared_agent_caller("agent-1"))
        assert engine.touched is False, name
        with pytest.raises(bv.BoardAccessRefused):
            call(None)
        assert engine.touched is False, name


def test_caller_context_constructors():
    human = bv.human_caller(node_id=NODE)
    assert human.is_human and human.kind == "human" and human.node_id == NODE
    with pytest.raises(ValueError):
        bv.declared_agent_caller("")
    agent = bv.declared_agent_caller("worker-1", task_id="t-1", project_id="p-1")
    assert agent.kind == "declared_agent" and not agent.is_human
    with pytest.raises(bv.BoardAccessRefused):
        bv.require_human(agent)
    assert bv.require_human(human) is human


def test_board_views_has_no_html_or_web_framework_imports():
    root = Path(bv.__file__).parent
    for path in sorted(root.glob("*.py")):
        src = path.read_text(encoding="utf-8")
        assert not re.search(
            r"^\s*(?:from|import)\s+(?:fastapi|uvicorn|pydantic|starlette)\b",
            src,
            re.M,
        ), path.name
        assert not re.search(
            r"^\s*(?:from|import)\s+workflow_app\.board\b", src, re.M
        ), path.name
        assert not re.search(r"<html|<body|<div|<form|<table", src, re.I), path.name


def test_task_list_filters_parse_baseline_and_area_type():
    default = bv.TaskListFilters.from_query({})
    assert default.statuses == list(bv.DEFAULT_STATUSES)
    assert default.page == 1 and default.per_page == bv.DEFAULT_PER_PAGE
    assert default.area_type is None and default.explicit_none is False

    none = bv.TaskListFilters.from_query({"status": ["NONE"]})
    assert none.statuses == [] and none.explicit_none is True
    assert "WAITING_FOR_REVIEW" in bv.DEFAULT_STATUSES
    assert "WAITING_FOR_REVIEW" in bv.ALL_STATUSES
    assert "DELIVERED" not in bv.DEFAULT_STATUSES
    assert "CANCEL" not in bv.DEFAULT_STATUSES

    picked = bv.TaskListFilters.from_query(
        {"status": ["IN_REVIEW", "WAITING_FOR_REVIEW"], "page": ["0"],
         "per_page": ["9999"], "q": ["x"], "form_id": ["feature"],
         "project_id": ["p"], "area_type": ["frontend"]}
    )
    assert picked.statuses == ["IN_REVIEW", "WAITING_FOR_REVIEW"]
    assert picked.page == 1 and picked.per_page == bv.MAX_PER_PAGE
    assert picked.search == "x" and picked.form_id == "feature"
    assert picked.project_id == "p" and picked.area_type == "frontend"

    unknown = bv.TaskListFilters.from_query({"status": ["BOGUS"]})
    assert unknown.statuses == list(bv.DEFAULT_STATUSES)
    bad_numbers = bv.TaskListFilters.from_query(
        {"page": ["x"], "per_page": ["y"]}
    )
    assert bad_numbers.page == 1 and bad_numbers.per_page == bv.DEFAULT_PER_PAGE

    legacy = bv.TaskListFilters.from_query(
        {"area_type": ["frontend"]}, parse_area_type=False
    )
    assert legacy.area_type is None


def test_summary_range_mapping():
    assert bv.parse_summary_range({}) == ("all", None)
    assert bv.parse_summary_range({"range": ["7"]}) == ("7", 7)
    assert bv.parse_summary_range({"range": ["14"]}) == ("14", 14)
    assert bv.parse_summary_range({"range": ["30"]}) == ("30", 30)
    assert bv.parse_summary_range({"range": ["bogus"]}) == ("all", None)


def test_setting_redaction_helpers():
    assert (
        setmod.redact_uri("postgresql://alice:s3cret@db.example:5432/workflow")
        == "postgresql://***@db.example:5432/workflow"
    )
    assert setmod.redact_uri(None) is None
    entry = {
        "command": "workflow-app",
        "args": ["mcp"],
        "env": {"API_TOKEN": "tok", "MODE": "dev"},
        "headers": {"Authorization": "Bearer abc"},
        "api_key": "k",
        "url": "postgresql://u:p@h/d",
    }
    redacted = setmod.redact_mcp_entry(entry)
    assert redacted["env"] == {"API_TOKEN": "***", "MODE": "***"}
    assert redacted["headers"] == {"Authorization": "***"}
    assert redacted["api_key"] == "***"
    assert redacted["url"] == "postgresql://***@h/d"
    assert "p" not in json.dumps(redacted["url"]).split("://", 1)[1].split("@")[0]
    assert redacted["args"] == ["mcp"]


def test_dto_area_ready_fields():
    assert bv.implicit_area("p") == "p:backend"
    assert bv.IMPLICIT_AREA_TYPE == "backend"
    slot = bv.SlotView(
        slot_type="Q", slot_ref="Q1", slot_id=1, label="Q1"
    )
    assert slot.area_type == "backend"
    assert slot.author is None and slot.filled_by is None
    assert slot.step_id is None
    track = bv.TrackView(track_id="t", area_id="p:backend")
    assert track.implicit is True and track.area_type == "backend"
    detail = bv.TaskDetailView(
        task={}, task_id="t", project_id="p", area_id="p:backend"
    )
    assert detail.tracks == [] and detail.area_type == "backend"
    assert detail.step_id is None


def test_parse_slot_form_maps_legacy_keys():
    parsed = bv.parse_slot_form(
        "t-1",
        {
            "qa_11": " blue ",
            "fn_22_0": "DEFER",
            "dn_33": "REJECT",
            "junk": "ignored",
            "qa_x": "ignored",
            "fn_bad": "ignored",
        },
    )
    assert parsed.task_id == "t-1" and parsed.legacy_ledger is True
    by_type = {answer.slot_type: answer for answer in parsed.answers}
    assert set(by_type) == {"Q", "F", "D"}
    assert by_type["Q"].slot_id == 11 and by_type["Q"].value == "blue"
    assert by_type["Q"].legacy_ref == "11"
    assert by_type["F"].review_id == 22 and by_type["F"].finding_index == 0
    assert by_type["F"].legacy_ref == "22_0"
    assert by_type["D"].slot_id == 33 and by_type["D"].legacy_ref == "33"


class _NoTokenTableEngine:
    def fetchone(self, sql, params=()):
        assert "information_schema.tables" in sql
        return None

    def fetchall(self, *args, **kwargs):
        raise AssertionError("absent token_usage must not be queried")


def test_token_rows_degrade_when_token_usage_table_absent():
    assert summod._token_rows(_NoTokenTableEngine(), None) == []
    assert summod._token_rows(_NoTokenTableEngine(), 123) == []


# --- DB-backed view-model tests ---------------------------------------------


def _db_available() -> bool:
    try:
        engine = connect(load_config().db_dsn)
        try:
            return bool(engine.health().get("ok"))
        finally:
            engine.close()
    except Exception:
        return False


requires_db = pytest.mark.skipif(not _db_available(), reason="no local Postgres")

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


def _cleanup(engine) -> None:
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
            "OR agent_id LIKE %s",
            (PREFIX + "%", NODE, PREFIX + "%"),
        ),
        ("DELETE FROM tasks WHERE task_id LIKE %s", (PREFIX + "%",)),
        ("DELETE FROM project_locations WHERE project_id = %s", (PROJECT,)),
        ("DELETE FROM nodes WHERE node_id = %s", (NODE,)),
        ("DELETE FROM projects WHERE project_id = %s", (PROJECT,)),
    ]
    for sql, params in statements:
        try:
            engine.execute(sql, params)
        except Exception:
            pass


@pytest.fixture()
def engine():
    eng = connect(load_config().db_dsn)
    eng.execute(
        "INSERT INTO projects (project_id, name) VALUES (%s, %s) "
        "ON CONFLICT (project_id) DO NOTHING",
        (PROJECT, PROJECT),
    )
    eng.execute(
        "INSERT INTO nodes (node_id, created_at) VALUES (%s, %s) "
        "ON CONFLICT (node_id) DO NOTHING",
        (NODE, now_epoch()),
    )
    yield eng
    _cleanup(eng)
    eng.close()


def _task(engine, suffix: str, form_id: str = "feature") -> dict:
    task_id = PREFIX + suffix
    return create_task(
        engine, form_id, f"test {task_id}", PROJECT, task_id=task_id
    )


@requires_db
def test_task_list_filters_facets_pagination_and_area_type(engine):
    t1 = _task(engine, "list-a")
    _task(engine, "list-b")
    t3 = _task(engine, "list-c")
    engine.execute(
        "UPDATE tasks SET status = 'WAITING_FOR_REVIEW' WHERE task_id = %s",
        (t3["task_id"],),
    )
    t4 = _task(engine, "list-d")
    engine.execute(
        "UPDATE tasks SET status = 'CANCEL' WHERE task_id = %s", (t4["task_id"],)
    )
    t5 = _task(engine, "list-e")
    engine.execute(
        "UPDATE tasks SET status = 'DELIVERED' WHERE task_id = %s",
        (t5["task_id"],),
    )

    caller = bv.human_caller()
    default = bv.build_task_list(engine, caller, {"project_id": [PROJECT]})
    ids = {item.task_id for item in default.items}
    assert t1["task_id"] in ids
    assert t3["task_id"] in ids
    assert t4["task_id"] not in ids  # CANCEL excluded by DEFAULT_STATUSES
    assert t5["task_id"] not in ids  # DELIVERED excluded by DEFAULT_STATUSES
    assert default.total == 3 and default.shown == 3
    assert default.counts["WAITING_FOR_REVIEW"] == 1
    assert default.counts["CANCEL"] == 1
    assert default.counts["DELIVERED"] == 1
    assert default.filters.statuses == list(bv.DEFAULT_STATUSES)
    assert PROJECT in default.facets.projects
    assert "feature" in default.facets.forms
    assert bv.IMPLICIT_AREA_TYPE in default.facets.area_types

    none = bv.build_task_list(
        engine, caller, {"project_id": [PROJECT], "status": ["NONE"]}
    )
    assert none.items == [] and none.total == 0
    assert none.filters.explicit_none is True

    frontend = bv.build_task_list(
        engine,
        caller,
        {"project_id": [PROJECT], "area_type": ["frontend"]},
    )
    assert frontend.items == [] and frontend.filters.area_type == "frontend"
    assert "frontend" in frontend.facets.area_types

    legacy = bv.build_task_list(
        engine,
        caller,
        {"project_id": [PROJECT], "area_type": ["frontend"]},
        parse_area_type=False,
    )
    assert legacy.filters.area_type is None
    assert t1["task_id"] in {item.task_id for item in legacy.items}

    page1 = bv.build_task_list(
        engine,
        caller,
        {"project_id": [PROJECT], "per_page": ["2"], "page": ["1"]},
    )
    page2 = bv.build_task_list(
        engine,
        caller,
        {"project_id": [PROJECT], "per_page": ["2"], "page": ["2"]},
    )
    assert page1.per_page == 2 and len(page1.items) == 2
    assert page2.page == 2 and len(page2.items) == 1
    assert not (
        {item.task_id for item in page1.items}
        & {item.task_id for item in page2.items}
    )

    found = bv.build_task_list(
        engine, caller, {"project_id": [PROJECT], "q": ["list-a"]}
    )
    assert [item.task_id for item in found.items] == [t1["task_id"]]

    item = next(i for i in default.items if i.task_id == t1["task_id"])
    assert item.area_id == bv.implicit_area(PROJECT)
    assert item.area_type == bv.IMPLICIT_AREA_TYPE
    assert item.step_id == "feature-v3-01-intake"
    assert item.tracks and item.tracks[0].implicit is True
    assert item.tracks[0].area_id == bv.implicit_area(PROJECT)


@requires_db
def test_exported_query_helpers_work_for_human_caller(engine):
    task_id = PREFIX + "helpers"
    _task(engine, "helpers")
    caller = bv.human_caller()
    assert isinstance(bv.living_workers(engine, caller), list)
    assert bv.stale_after_minutes(engine, caller) >= 1
    assert isinstance(bv.migration_warnings(engine, caller), list)
    row = bv.load_task_row(engine, caller, task_id)
    assert row is not None and row["task_id"] == task_id
    definition = bv.load_form_definition(
        engine, caller, row["form_id"], row["form_version"]
    )
    assert definition["found"] is True and definition["phases"]
    assert bv.phase_names_for(
        engine, caller, row["form_id"], row["form_version"]
    ) == [str(entry.get("phase") or "") for entry in definition["phases"]]
    assert bv.load_claims(engine, caller, task_id) == []
    assert bv.load_decisions(engine, caller, task_id) == []
    assert bv.load_reviews(engine, caller, task_id) == []
    assert bv.load_artifacts(engine, caller, task_id) == []
    assert bv.build_slots(engine, caller, dict(row)) == []


@requires_db
def test_dashboard_assembles_all_sections_and_ignores_legacy_area_type(engine):
    task = _task(engine, "dash")
    view = bv.build_dashboard(
        engine,
        bv.human_caller(node_id=NODE),
        NODE,
        query={"area_type": ["frontend"], "range": ["7"]},
    )
    assert isinstance(view, bv.DashboardView)
    assert view.node_id == NODE
    assert view.task_list.filters.area_type is None
    assert task["task_id"] in {item.task_id for item in view.task_list.items}
    assert isinstance(view.strip, bv.StatusStripView)
    assert isinstance(view.node_pause, bv.NodePauseView)
    assert isinstance(view.gates, bv.GatesView)
    assert isinstance(view.pending_area, bv.PendingAreaView)
    assert isinstance(view.summary, bv.SummaryView)
    assert view.summary.total >= 1
    assert isinstance(view.ledger, bv.LedgerView)
    assert isinstance(view.control_summary, bv.ControlSummaryView)
    assert isinstance(view.status, bv.StatusView)
    assert isinstance(view.warnings, list)


@requires_db
def test_task_detail_tracks_areas_slots_actions_and_gate_form(engine):
    task_id = PREFIX + "detail"
    _task(engine, "detail")
    worker = declare_role(
        engine,
        "worker",
        pid=991101,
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
    view = bv.build_task_detail(
        engine, bv.human_caller(node_id=NODE), task_id, NODE
    )
    assert view.task_id == task_id and view.project_id == PROJECT
    assert view.area_id == bv.implicit_area(PROJECT)
    assert view.area_type == bv.IMPLICIT_AREA_TYPE
    assert view.tracks and view.tracks[0].implicit is True
    assert view.tracks[0].area_id == bv.implicit_area(PROJECT)
    assert view.step_id == "feature-v3-01-intake"
    assert view.phases and view.step_id != view.phases[0].phase
    assert view.phase_sequence is not None and view.phase_sequence.track is not None
    assert view.gate_form.mode == "human"
    assert view.gate_form.gate_name == "charter-gate"
    assert view.gate_form.verdicts == ["proceed"]
    assert view.actions.can_park is True and view.actions.can_cancel is True
    assert view.actions.can_spawn is False
    assert "spawn" in view.actions.refusals
    assert view.holding_claim is None
    assert view.reviews == [] and view.decisions == []
    q_slot = next(slot for slot in view.slots if slot.slot_type == "Q")
    assert q_slot.slot_id == qa["qa_id"]
    assert q_slot.author == worker and q_slot.filled_by is None
    assert q_slot.step_id == view.step_id
    assert q_slot.area_id == view.area_id and q_slot.area_type == bv.IMPLICIT_AREA_TYPE
    assert q_slot.form_field == f"qa_{qa['qa_id']}"
    assert any(slot.name == "plan.md" for slot in view.artifact_slots)


@requires_db
def test_task_detail_show_phase_and_size_parity(engine):
    task_id = PREFIX + "showphase"
    _task(engine, "showphase")
    engine.execute(
        "INSERT INTO artifacts (task_id, name, phase, kind, content_ref, "
        "created_at, created_by) VALUES (%s, 'plan.md', 'plan', 'document', "
        "%s, %s, 'human')",
        (task_id, "# Plan\n" + ("x" * 120), now_epoch()),
    )
    view = bv.build_task_detail(
        engine, bv.human_caller(node_id=NODE), task_id, NODE
    )
    assert view.phase_sequence is not None
    modal_slots = [
        slot
        for phase in view.phase_sequence.phases
        for slot in phase.artifact_slots
    ]
    assert modal_slots and view.artifact_slots
    assert all(slot.show_phase is False for slot in modal_slots)
    assert all(slot.show_phase is True for slot in view.artifact_slots)
    assert all(slot.show_size is True for slot in modal_slots)
    assert all(slot.show_size is False for slot in view.artifact_slots)
    assert not (
        {id(slot) for slot in modal_slots}
        & {id(slot) for slot in view.artifact_slots}
    ), "flat-list slots must be copies, not the modal slot objects"

    from workflow_app.board import _render_task_detail_html

    html = _render_task_detail_html(view)
    artifacts_at = html.index("<h2>Artifacts</h2>")
    before, after = html[:artifacts_at], html[artifacts_at:]
    assert 'art-age">phase ' not in before
    assert 'art-age">phase ' in after
    assert 'class="art-size' in before
    assert 'class="art-size' not in after


@requires_db
def test_task_detail_actions_for_parked_and_cancelled(engine):
    task_id = PREFIX + "actions"
    _task(engine, "actions")
    stale_park_task(engine, task_id, actor="human")
    parked = bv.build_task_detail(engine, bv.human_caller(), task_id, None)
    assert parked.task["status"] == "ON_STALE"
    assert parked.actions.can_resume is True and parked.actions.can_park is False
    assert parked.actions.can_spawn is False
    assert "parked" in (parked.spawn.reason or "")
    engine.execute(
        "UPDATE tasks SET status = 'CANCEL' WHERE task_id = %s", (task_id,)
    )
    cancelled = bv.build_task_detail(engine, bv.human_caller(), task_id, None)
    assert cancelled.actions.can_cancel is False
    assert cancelled.actions.can_spawn is False
    assert "CANCEL" in (cancelled.spawn.reason or "")
    with pytest.raises(bv.BoardNotFoundError):
        bv.build_task_detail(
            engine, bv.human_caller(), PREFIX + "missing", None
        )


@requires_db
def test_gates_strip_and_status_views(engine):
    task_id = PREFIX + "gates"
    _task(engine, "gates")
    decision = fill_decision(engine, task_id, "charter-gate", "proceed")
    gates = bv.build_gates(engine, bv.human_caller())
    gate = next(
        g for g in gates.gates if g.decision_id == decision["decision_id"]
    )
    assert gate.task_id == task_id and gate.project_id == PROJECT
    assert gate.area_id == bv.implicit_area(PROJECT)
    assert gate.gate == "charter-gate" and gate.verdict == "proceed"
    assert gate.status == "HELD"

    strip = bv.build_status_strip(engine, bv.human_caller())
    assert strip.pending_gates >= 1
    engine.execute(
        "UPDATE tasks SET status = 'WAITING_FOR_REVIEW' WHERE task_id = %s",
        (task_id,),
    )
    strip2 = bv.build_status_strip(engine, bv.human_caller())
    assert strip2.needs_review >= 1

    engine.execute(
        "INSERT INTO notices (task_id, recipient_role, notice_type, body, "
        "is_pending, created_at) VALUES (%s, 'worker', 'spawn_unavailable', "
        "%s, true, %s)",
        (task_id, json.dumps({"message": "codex binary missing"}), now_epoch()),
    )
    declare_role(
        engine,
        "worker",
        pid=991103,
        harness="codex",
        task_id=task_id,
        node_id=NODE,
        project_id=PROJECT,
    )
    status = bv.build_status(engine, bv.human_caller())
    assert any(
        alert.task_id == task_id and alert.message == "codex binary missing"
        for alert in status.spawn_alerts
    )
    assert status.pending_notices >= 1 and status.held_decisions >= 1
    assert status.by_status and all("status" in row for row in status.by_status)
    assert status.agents_by_role and any(
        row.get("role") == "worker" and row.get("n", 0) >= 1
        for row in status.agents_by_role
    )


@requires_db
def test_pending_area_node_pause_and_ledger_views(engine):
    task_id = PREFIX + "misc"
    _task(engine, "misc")

    added = pending_add(
        engine,
        PREFIX + "idea",
        source="plane",
        author="plane",
        project_id=PROJECT,
    )
    area = bv.build_pending_area(engine, bv.human_caller())
    assert area.available is True
    assert any(item.pending_id == added["pending_id"] for item in area.items)
    pending_decide(engine, added["pending_id"], "dismiss", actor="human")
    area2 = bv.build_pending_area(engine, bv.human_caller())
    assert all(item.pending_id != added["pending_id"] for item in area2.items)

    no_node = bv.build_node_pause(engine, bv.human_caller(), None)
    assert no_node.mode == "no_node" and no_node.available is False
    ready = bv.build_node_pause(engine, bv.human_caller(node_id=NODE), NODE)
    assert ready.mode == "ready" and ready.available is True
    assert ready.paused is False
    set_node_paused(engine, NODE, True, "human")
    pause_view = bv.build_node_pause(
        engine, bv.human_caller(node_id=NODE), NODE
    )
    assert pause_view.paused is True and pause_view.paused_by == "human"
    assert pause_view.clean is True
    assert pause_view.counts == {"working": 0, "held": 0, "stale": 0}

    worker = declare_role(
        engine,
        "worker",
        pid=991102,
        harness="codex",
        task_id=task_id,
        node_id=NODE,
        project_id=PROJECT,
    )["agent_id"]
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
    ledger = bv.build_ledger(
        engine,
        bv.human_caller(),
        {"ledger_task": [task_id], "ledger_resolver": ["worker"]},
    )
    assert ledger.available is True
    assert ledger.task_filter == task_id and ledger.resolver_filter == "worker"
    assert len(ledger.rows) == 1
    row = ledger.rows[0]
    assert row.resolution == "60s" and row.resolved_by == "worker"
    assert row.author == worker and row.filled_by is None
    assert ledger.counts["adopted"] == 1


@requires_db
def test_summary_and_csv_views(engine):
    _task(engine, "sum-1")
    t2 = _task(engine, "sum-2")
    engine.execute(
        "UPDATE tasks SET status = 'DELIVERED', updated_at = %s "
        "WHERE task_id = %s",
        (now_epoch(), t2["task_id"]),
    )
    view = bv.build_summary(engine, bv.human_caller(), query={"range": ["7"]})
    assert isinstance(view, bv.SummaryView)
    assert view.total >= 2 and view.delivered >= 1
    assert view.delivered_pct == round(100 * view.delivered / view.total)
    assert view.by_status.get("PLANNED", 0) >= 1
    assert view.by_status.get("DELIVERED", 0) >= 1
    assert len(view.trend) == 1
    project = next(p for p in view.projects if p["project_id"] == PROJECT)
    assert int(project["total"]) >= 2 and int(project["delivered"]) >= 1
    assert isinstance(view.token_days, list)

    all_view = bv.build_summary(engine, bv.human_caller(), days=None)
    assert len(all_view.trend) == 6
    csv = bv.build_summary_csv(engine, bv.human_caller(), {"range": ["all"]})
    lines = csv.splitlines()
    assert lines[0] == "section,key,value"
    assert f"kpi,total_tasks,{all_view.total}" in lines
    assert f"kpi,delivered_pct,{all_view.delivered_pct}" in lines
    assert f"status,PLANNED,{all_view.by_status.get('PLANNED', 0)}" in lines
    total = int(project["total"] or 0)
    delivered = int(project["delivered"] or 0)
    assert f"project,{PROJECT},{delivered}/{total}" in lines
    assert csv.endswith("\n")


@requires_db
def test_projects_helpers_and_guard_install_views(engine, tmp_path):
    _task(engine, "proj")
    repo = tmp_path / "repo"
    repo.mkdir()
    engine.execute(
        "INSERT INTO project_locations (project_id, node_id, repo, harness, "
        "created_at, created_by, updated_at, updated_by) "
        "VALUES (%s, %s, %s, 'codex', %s, 'human', %s, 'human') "
        "ON CONFLICT (project_id, node_id) DO UPDATE "
        "SET repo = EXCLUDED.repo, harness = EXCLUDED.harness",
        (PROJECT, NODE, str(repo), now_epoch(), now_epoch()),
    )
    engine.execute(
        "INSERT INTO agents (agent_id, pid, harness, role, project_id, "
        "node_id, bound_by, created_at) VALUES "
        "('test-bv-helper', 999991, 'codex', 'helper', %s, %s, 'human', %s) "
        "ON CONFLICT (agent_id) DO NOTHING",
        (PROJECT, NODE, now_epoch()),
    )
    view = bv.build_projects(engine, bv.human_caller(node_id=NODE), NODE)
    project = next(p for p in view.projects if p.project_id == PROJECT)
    assert project.area_id == bv.implicit_area(PROJECT)
    assert project.area_type == bv.IMPLICIT_AREA_TYPE
    assert project.repo == str(repo) and project.on_this_node is True
    assert project.location_text == str(repo)
    assert project.guard_status in ("installed", "not installed")
    assert project.counts.get("PLANNED", 0) >= 1
    assert project.areas and project.areas[0].area_id == bv.implicit_area(PROJECT)
    assert view.registration_options.node_registered is True
    assert view.registration_options.area_types == [bv.IMPLICIT_AREA_TYPE]
    assert view.registration_options.harnesses == ["claude", "codex"]
    assert any(
        p.project_id == PROJECT for p in view.registration_options.projects
    )
    assert view.helpers.node_id == NODE
    binding = next(
        b for b in view.helpers.bindings if b.agent_id == "test-bv-helper"
    )
    assert binding.pid == 999991 and binding.role == "helper"
    assert binding.live is False

    options = bv.build_registration_options(
        engine, bv.human_caller(node_id=NODE), NODE
    )
    assert options.node_registered is True
    guard = bv.build_guard_install(
        engine, bv.human_caller(node_id=NODE), NODE
    )
    assert guard.node_id == NODE and guard.harnesses == ["claude", "codex"]
    assert any(p.project_id == PROJECT for p in guard.projects)
    helpers = bv.build_helpers(engine, bv.human_caller(node_id=NODE), NODE)
    assert any(b.agent_id == "test-bv-helper" for b in helpers.bindings)


@requires_db
def test_general_info_and_settings_views(engine, tmp_path):
    (tmp_path / "node_id").write_text(NODE, encoding="utf-8")
    config = Config(
        db_dsn="postgresql://alice:s3cret@db.example:5432/workflow",
        app_version="7.0.6",
        run_dir=str(tmp_path),
        board_host="127.0.0.1",
        board_port=8799,
    )
    info = bv.build_general_info(
        engine, bv.human_caller(node_id=NODE), config
    )
    assert info.node_id == NODE
    assert info.node_version == "7.0.6"
    assert info.db_target == "postgresql://***@db.example:5432/workflow"
    assert "s3cret" not in (info.db_target or "")
    assert info.board_host == "127.0.0.1" and info.board_port == 8799
    assert info.run_dir == str(tmp_path)
    assert info.banner_kind in ("none", "bad", "ok_ahead", "ok_match")

    settings = bv.build_settings(
        engine, bv.human_caller(node_id=NODE), config, tab="mcp"
    )
    assert isinstance(settings, bv.SettingsView)
    assert settings.tab == "mcp"
    assert settings.general is not None and settings.general.node_id == NODE
    assert settings.mcp is not None and len(settings.mcp.harnesses) == 2
    for harness in settings.mcp.harnesses:
        assert harness.harness in ("claude", "codex")
        if harness.entry is not None:
            assert "s3cret" not in json.dumps(harness.entry)
    mcp = bv.build_mcp_registration(bv.human_caller())
    assert {h.harness for h in mcp.harnesses} == {"claude", "codex"}


@requires_db
def test_task_trace_pagination(engine):
    task_id = PREFIX + "trace"
    _task(engine, "trace")
    caller = bv.human_caller()
    baseline = bv.build_task_trace(engine, caller, task_id, limit=200)
    base_count = len(baseline.events)
    now = now_epoch()
    for index in range(5):
        engine.execute(
            "INSERT INTO worklog (task_id, agent_id, entry, created_at, "
            "created_by) VALUES (%s, %s, %s, %s, 'human')",
            (task_id, "worker", f"entry-{index}", now + index),
        )
    first = bv.build_task_trace(engine, caller, task_id, limit=2)
    assert first.task_id == task_id and len(first.events) == 2
    assert first.has_more is True and first.next_cursor == "2"
    walked = list(first.events)
    cursor = first.next_cursor
    while cursor:
        page = bv.build_task_trace(
            engine, caller, task_id, cursor=cursor, limit=2
        )
        walked.extend(page.events)
        cursor = page.next_cursor if page.has_more else None
    assert len(walked) == base_count + 5
    keys = [(event.kind, event.source_id) for event in walked]
    assert len(keys) == len(set(keys))
    stamps = [int(event.timestamp or 0) for event in walked]
    assert stamps == sorted(stamps, reverse=True)
    with pytest.raises(bv.BoardNotFoundError):
        bv.build_task_trace(engine, caller, PREFIX + "missing")


@requires_db
def test_artifact_content_modes_caps_and_containment(engine, tmp_path):
    task_id = PREFIX + "art"
    _task(engine, "art")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "ok.md").write_text("# OK\nbody\n", encoding="utf-8")
    (repo / "long.md").write_text("y" * 200_001, encoding="utf-8")
    (tmp_path / "outside.md").write_text("secret\n", encoding="utf-8")
    engine.execute(
        "INSERT INTO project_locations (project_id, node_id, repo, harness, "
        "created_at, created_by, updated_at, updated_by) "
        "VALUES (%s, %s, %s, 'codex', %s, 'human', %s, 'human') "
        "ON CONFLICT (project_id, node_id) DO UPDATE SET repo = EXCLUDED.repo",
        (PROJECT, NODE, str(repo), now_epoch(), now_epoch()),
    )

    def add_artifact(name: str, ref: str) -> int:
        row = engine.fetchone(
            "INSERT INTO artifacts (task_id, name, phase, kind, content_ref, "
            "created_at, created_by) VALUES (%s, %s, 'intake', 'document', "
            "%s, %s, 'human') RETURNING artifact_id",
            (task_id, name, ref, now_epoch()),
        )
        return int(row["artifact_id"])

    inline_ref = "# Title\n\n" + ("line\n" * 10)
    inline = add_artifact("inline.md", inline_ref)
    big_ref = "# Big\n" + ("x" * 200_001)
    big = add_artifact("big.md", big_ref)
    commits = add_artifact("impl-commits", json.dumps(["a" * 40, "b" * 40]))
    inner = add_artifact("ok.md", "ok.md")
    long_file = add_artifact("long.md", "long.md")
    escaped = add_artifact("outside.md", "../outside.md")

    caller = bv.human_caller(node_id=NODE)
    missing = bv.build_artifact_content(engine, caller, task_id, 999999999, NODE)
    assert missing.status == 404 and missing.mode == "missing"
    inline_view = bv.build_artifact_content(
        engine, caller, task_id, inline, NODE
    )
    assert inline_view.status == 200 and inline_view.mode == "markdown"
    assert inline_view.markdown_text == inline_ref.strip()
    assert inline_view.inline_length == len(inline_ref.strip())
    assert inline_view.area_id == bv.implicit_area(PROJECT)
    assert "inline document" in inline_view.content_ref_display
    big_view = bv.build_artifact_content(engine, caller, task_id, big, NODE)
    assert big_view.mode == "inline_too_large"
    assert big_view.inline_length == len(big_ref)
    assert "200 KB render cap" in big_view.message
    commits_view = bv.build_artifact_content(
        engine, caller, task_id, commits, NODE
    )
    assert commits_view.mode == "commit_list"
    assert commits_view.items == ["a" * 40, "b" * 40]
    inner_view = bv.build_artifact_content(
        engine, caller, task_id, inner, NODE
    )
    assert inner_view.mode == "markdown" and "# OK" in inner_view.markdown_text
    long_view = bv.build_artifact_content(
        engine, caller, task_id, long_file, NODE
    )
    assert long_view.mode == "markdown"
    assert len(long_view.markdown_text) == 200_000
    escaped_view = bv.build_artifact_content(
        engine, caller, task_id, escaped, NODE
    )
    assert escaped_view.mode == "unreadable"
    assert "secret" not in (escaped_view.markdown_text or "")
