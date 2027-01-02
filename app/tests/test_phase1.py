"""Phase 1 tests: the 22 tables, the seeds, form validation, install idempotence.

Needs a live Postgres (the local dev cluster, database `workflow`). Skipped
when the DB is unreachable — but Phase 1 is only verified when they run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from workflow_app.config import load_config
from workflow_app.db import connect
from workflow_app.forms import FormValidationError, validate_form
from workflow_app.update import (
    apply_migrations,
    applied_migrations,
    rollback_migration,
)
from workflow_app.seeds import apply_seeds

APP_DIR = Path(__file__).resolve().parent.parent
MIGRATIONS_DIR = APP_DIR / "migrations"
SEEDS_DIR = APP_DIR / "seeds"

EXPECTED_TABLES = {
    "projects",
    "agent_roles",
    "forms",
    "transitions",
    "tasks",
    "claims",
    "notices",
    "inbox",
    "qa",
    "reviews",
    "worklog",
    "artifacts",
    "agents",
    "decisions",
    "init_receipts",
    "defect_ledger",
    "guard_policy",
    "routing_table",
    "config",
    "metrics",
    "audit_trail",
    "nodes",
    "project_locations",
}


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


def _tables(engine) -> set[str]:
    rows = engine.fetchall(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
    )
    return {row["tablename"] for row in rows}


@requires_db
def test_schema_has_all_24_tables() -> None:
    engine = connect(load_config().db_dsn)
    try:
        apply_migrations(engine, MIGRATIONS_DIR)
        assert EXPECTED_TABLES <= _tables(engine)
    finally:
        engine.close()


@requires_db
def test_seeds_load() -> None:
    engine = connect(load_config().db_dsn)
    try:
        apply_migrations(engine, MIGRATIONS_DIR)
        seeded = apply_seeds(engine, SEEDS_DIR)
        assert seeded["forms"] == 19  # families through feature v6 + bugfix/review v5
        assert seeded["transitions"] == 34  # + WAITING_FOR_REVIEW + human-order CANCEL edges (form v2)
        assert seeded["agent_roles"] == 4  # no reviewer role
        assert seeded["config"] == 11
        assert seeded["guard_policy"] == 1
        forms = engine.fetchall("SELECT form_id, form_version FROM forms ORDER BY form_id, form_version")
        assert [(row["form_id"], row["form_version"]) for row in forms] == [
            ("bugfix", 0), ("bugfix", 1), ("bugfix", 2), ("bugfix", 3), ("bugfix", 4), ("bugfix", 5),
            ("feature", 0), ("feature", 1), ("feature", 2), ("feature", 3),
            ("feature", 4), ("feature", 5), ("feature", 6),
            ("snippet-review", 0), ("snippet-review", 1), ("snippet-review", 2),
            ("snippet-review", 3), ("snippet-review", 4), ("snippet-review", 5),
        ]
        roles = engine.fetchall("SELECT name FROM agent_roles ORDER BY name")
        assert [row["name"] for row in roles] == ["helper", "plane", "scoper", "worker"]
        transitions = engine.fetchall(
            "SELECT from_status, to_status FROM transitions ORDER BY transition_id"
        )
        assert ("PLANNED", "IN_PROGRESS") in [(r["from_status"], r["to_status"]) for r in transitions]
        assert ("DONE", "IN_PROGRESS") in [(r["from_status"], r["to_status"]) for r in transitions]  # reopen
        assert ("IN_REVIEW", "CANCEL") in [(r["from_status"], r["to_status"]) for r in transitions]
        config = engine.fetchall(
            "SELECT config_key FROM config WHERE scope = 'global' ORDER BY config_key"
        )
        assert [row["config_key"] for row in config] == [
            "artifact_budget_chars",
            "codex_binary_path",
            "codex_queue_wake",
            "ladder.backoff_after",
            "ladder.challenge_window",
            "ladder.hot",
            "ladder.idle_cap_minutes",
            "ladder.lock_stale_seconds",
            "ladder.stale_after",
            "ladder.watch",
            "stale_after_days",
        ]
    finally:
        engine.close()


@requires_db
def test_seeds_are_idempotent() -> None:
    engine = connect(load_config().db_dsn)
    try:
        apply_migrations(engine, MIGRATIONS_DIR)
        apply_seeds(engine, SEEDS_DIR)
        # Config counts global rows only: project rows come from install, not
        # from the seeds, so the total depends on how many projects exist.
        before = {
            "forms": engine.fetchone("SELECT count(*) AS n FROM forms")["n"],
            "transitions": engine.fetchone("SELECT count(*) AS n FROM transitions")["n"],
            "agent_roles": engine.fetchone("SELECT count(*) AS n FROM agent_roles")["n"],
            "config_global": engine.fetchone(
                "SELECT count(*) AS n FROM config WHERE scope = 'global'"
            )["n"],
        }
        apply_seeds(engine, SEEDS_DIR)
        after = {
            "forms": engine.fetchone("SELECT count(*) AS n FROM forms")["n"],
            "transitions": engine.fetchone("SELECT count(*) AS n FROM transitions")["n"],
            "agent_roles": engine.fetchone("SELECT count(*) AS n FROM agent_roles")["n"],
            "config_global": engine.fetchone(
                "SELECT count(*) AS n FROM config WHERE scope = 'global'"
            )["n"],
        }
        assert before == after == {
            "forms": 19,
            "transitions": 34,
            "agent_roles": 4,
            "config_global": 11,
        }
    finally:
        engine.close()


def test_form_validation_rejects_bad_order() -> None:
    form = json.loads((SEEDS_DIR / "forms.json").read_text(encoding="utf-8"))["forms"][0]
    bad = dict(form, phases=list(reversed(form["phases"])))
    with pytest.raises(FormValidationError):
        validate_form(bad)


def test_form_validation_rejects_unknown_gate() -> None:
    form = json.loads((SEEDS_DIR / "forms.json").read_text(encoding="utf-8"))["forms"][0]
    bad_phases = [dict(entry) for entry in form["phases"]]
    bad_phases[0] = dict(bad_phases[0], gate="no-such-gate")
    with pytest.raises(FormValidationError):
        validate_form(dict(form, phases=bad_phases))


def test_form_validation_rejects_unknown_artifact() -> None:
    form = json.loads((SEEDS_DIR / "forms.json").read_text(encoding="utf-8"))["forms"][0]
    bad_phases = [dict(entry) for entry in form["phases"]]
    bad_phases[0] = dict(bad_phases[0], artifacts=["no-such-artifact.md"])
    with pytest.raises(FormValidationError):
        validate_form(dict(form, phases=bad_phases))


@requires_db
def test_two_form_versions_can_coexist() -> None:
    engine = connect(load_config().db_dsn)
    try:
        apply_migrations(engine, MIGRATIONS_DIR)
        apply_seeds(engine, SEEDS_DIR)
        engine.execute(
            "INSERT INTO forms (form_id, form_version, schema_version) VALUES ('feature', 99, 1)"
        )
        rows = engine.fetchall(
            "SELECT form_version FROM forms WHERE form_id = 'feature' ORDER BY form_version"
        )
        assert [row["form_version"] for row in rows] == [0, 1, 2, 3, 4, 5, 6, 99]
    finally:
        # Clean up even on failure: a leftover v99 would become the
        # "latest" feature form for every later test.
        engine.execute("DELETE FROM forms WHERE form_id = 'feature' AND form_version = 99")
        engine.close()


@requires_db
def test_config_global_key_is_unique() -> None:
    engine = connect(load_config().db_dsn)
    try:
        apply_migrations(engine, MIGRATIONS_DIR)
        apply_seeds(engine, SEEDS_DIR)
        with pytest.raises(Exception):
            engine.execute(
                "INSERT INTO config (config_key, scope, project_id, config_value) "
                "VALUES ('ladder.hot', 'global', NULL, '99')"
            )
    finally:
        engine.close()


@requires_db
def test_migrations_roll_forward_and_back() -> None:
    # Last: it rolls the whole chain back (0016, 0015, 0014, 0013, 0012, 0011, 0010, 0009, 0008, 0007, 0006, 0005,
    # 0004, 0003, 0002), drops the tables, then re-applies, leaving the DB
    # usable. (Was test_migration_0002_rolls_forward_and_back, when 0002 was
    # the only migration after the scaffold. Rolling back 0002 alone would
    # drop the tables while 0003/0004/0005/0006/0007/0008/0009/0010/0011/0012/0013 stayed
    # recorded as applied — their effects would be gone without being
    # re-applied — so the chain rolls back together, newest first.)
    engine = connect(load_config().db_dsn)
    try:
        apply_migrations(engine, MIGRATIONS_DIR)
        assert "0002_schema" in applied_migrations(engine)
        assert "0006_status_cancel" in applied_migrations(engine)
        assert "0007_guard_policy" in applied_migrations(engine)
        assert "0008_scenarios" in applied_migrations(engine)
        assert "0009_import_receipts" in applied_migrations(engine)
        assert "0010_project_version" in applied_migrations(engine)
        assert "0011_app_version" in applied_migrations(engine)
        assert "0012_topology" in applied_migrations(engine)
        assert "0013_app_version" in applied_migrations(engine)
        assert "0014_audit_columns" in applied_migrations(engine)
        assert "0015_app_version" in applied_migrations(engine)
        assert "0016_helper_binding" in applied_migrations(engine)
        assert "0020_windows_guard_policy" in applied_migrations(engine)
        assert "0021_token_usage" in applied_migrations(engine)
        assert "0022_decisiveness" in applied_migrations(engine)
        assert "0023_app_version" in applied_migrations(engine)
        assert "0024_node_pause" in applied_migrations(engine)
        assert "0025_slot_phase" in applied_migrations(engine)
        assert "0026_notice_ack_templates" in applied_migrations(engine)
        assert "0027_tool_error_discipline_templates" in applied_migrations(engine)
        assert "0028_review_dispatch_template" in applied_migrations(engine)
        assert "0029_artifact_budget" in applied_migrations(engine)
        assert "0030_read_scoping_templates" in applied_migrations(engine)
        assert "0031_codex_queue_wake" in applied_migrations(engine)
        assert "0032_codex_thread_id_capture" in applied_migrations(engine)
        assert "0033_close_evidence_deadlock" in applied_migrations(engine)
        assert "0034_reviewer_role" in applied_migrations(engine)
        assert "0035_spawn_retry" in applied_migrations(engine)
        assert "0036_signals_tick_slim_templates" in applied_migrations(engine)
        assert "0037_inline_artifacts_delegation_batch_templates" in applied_migrations(engine)
        assert "0039_form_v2_review_subagent" in applied_migrations(engine)
        assert "0042_agent_role_templates_v706" in applied_migrations(engine)
        assert "0043_feature_v3_plan_review_gate" in applied_migrations(engine)
        assert "0044_async_review_dispatch_template" in applied_migrations(engine)
        assert "0045_v706_fix1_templates" in applied_migrations(engine)
        rollback_migration(engine, MIGRATIONS_DIR, "0059_template_sync_repair")
        rollback_migration(engine, MIGRATIONS_DIR, "0058_prompt_audit_templates_forms")
        rollback_migration(engine, MIGRATIONS_DIR, "0057_spawn_by_human_order_templates")
        rollback_migration(engine, MIGRATIONS_DIR, "0056_supersede_report_artifact_templates")
        rollback_migration(engine, MIGRATIONS_DIR, "0055_project_notes_guidance_templates")
        rollback_migration(engine, MIGRATIONS_DIR, "0054_eta_wake_actor_handoff_token_category")
        rollback_migration(engine, MIGRATIONS_DIR, "0053_instruction_parallel_review_missing_artifact")
        rollback_migration(engine, MIGRATIONS_DIR, "0052_review_wake_fail_route_spawn_boundary")
        rollback_migration(engine, MIGRATIONS_DIR, "0051_cleanup_convention_templates_forms")
        rollback_migration(engine, MIGRATIONS_DIR, "0050_bugfix_review_v3_plane_intake_charter")
        rollback_migration(engine, MIGRATIONS_DIR, "0049_feature_v4_plane_intake_charter")
        rollback_migration(engine, MIGRATIONS_DIR, "0048_neutralize_template_codenames")
        rollback_migration(engine, MIGRATIONS_DIR, "0047_close_semantics")
        rollback_migration(engine, MIGRATIONS_DIR, "0046_phase_reference_cleanup")
        rollback_migration(engine, MIGRATIONS_DIR, "0045_v706_fix1_templates")
        rollback_migration(engine, MIGRATIONS_DIR,
                           "0044_async_review_dispatch_template")
        rollback_migration(engine, MIGRATIONS_DIR, "0043_feature_v3_plan_review_gate")
        rollback_migration(engine, MIGRATIONS_DIR, "0042_agent_role_templates_v706")
        rollback_migration(engine, MIGRATIONS_DIR, "0041_cancel_human_order_forms_v2")
        rollback_migration(engine, MIGRATIONS_DIR, "0040_v706_shutdown_sequence")
        rollback_migration(engine, MIGRATIONS_DIR, "0039_form_v2_review_subagent")
        rollback_migration(engine, MIGRATIONS_DIR,
                           "0038_directive_scoping_blocked_surface_templates")
        rollback_migration(engine, MIGRATIONS_DIR,
                           "0037_inline_artifacts_delegation_batch_templates")
        rollback_migration(engine, MIGRATIONS_DIR,
                           "0036_signals_tick_slim_templates")
        rollback_migration(engine, MIGRATIONS_DIR, "0035_spawn_retry")
        rollback_migration(engine, MIGRATIONS_DIR, "0034_reviewer_role")
        rollback_migration(engine, MIGRATIONS_DIR, "0033_close_evidence_deadlock")
        rollback_migration(engine, MIGRATIONS_DIR, "0032_codex_thread_id_capture")
        rollback_migration(engine, MIGRATIONS_DIR, "0031_codex_queue_wake")
        rollback_migration(engine, MIGRATIONS_DIR, "0030_read_scoping_templates")
        rollback_migration(engine, MIGRATIONS_DIR, "0029_artifact_budget")
        rollback_migration(engine, MIGRATIONS_DIR, "0028_review_dispatch_template")
        rollback_migration(engine, MIGRATIONS_DIR, "0027_tool_error_discipline_templates")
        rollback_migration(engine, MIGRATIONS_DIR, "0026_notice_ack_templates")
        rollback_migration(engine, MIGRATIONS_DIR, "0025_slot_phase")
        rollback_migration(engine, MIGRATIONS_DIR, "0024_node_pause")
        rollback_migration(engine, MIGRATIONS_DIR, "0023_app_version")
        rollback_migration(engine, MIGRATIONS_DIR, "0022_decisiveness")
        rollback_migration(engine, MIGRATIONS_DIR, "0021_token_usage")
        rollback_migration(engine, MIGRATIONS_DIR, "0020_windows_guard_policy")
        rollback_migration(engine, MIGRATIONS_DIR, "0016_helper_binding")
        rollback_migration(engine, MIGRATIONS_DIR, "0015_app_version")
        rollback_migration(engine, MIGRATIONS_DIR, "0014_audit_columns")
        rollback_migration(engine, MIGRATIONS_DIR, "0013_app_version")
        rollback_migration(engine, MIGRATIONS_DIR, "0012_topology")
        rollback_migration(engine, MIGRATIONS_DIR, "0011_app_version")
        rollback_migration(engine, MIGRATIONS_DIR, "0010_project_version")
        rollback_migration(engine, MIGRATIONS_DIR, "0009_import_receipts")
        rollback_migration(engine, MIGRATIONS_DIR, "0008_scenarios")
        rollback_migration(engine, MIGRATIONS_DIR, "0007_guard_policy")
        rollback_migration(engine, MIGRATIONS_DIR, "0006_status_cancel")
        rollback_migration(engine, MIGRATIONS_DIR, "0005_watcher_template")
        rollback_migration(engine, MIGRATIONS_DIR, "0004_decision_release")
        rollback_migration(engine, MIGRATIONS_DIR, "0003_phase_status")
        rollback_migration(engine, MIGRATIONS_DIR, "0002_schema")
        assert "0002_schema" not in applied_migrations(engine)
        assert EXPECTED_TABLES.isdisjoint(_tables(engine))
        assert apply_migrations(engine, MIGRATIONS_DIR) == [
            "0002_schema", "0003_phase_status", "0004_decision_release",
            "0005_watcher_template", "0006_status_cancel", "0007_guard_policy",
            "0008_scenarios", "0009_import_receipts", "0010_project_version",
            "0011_app_version", "0012_topology", "0013_app_version",
            "0014_audit_columns", "0015_app_version", "0016_helper_binding",
            "0020_windows_guard_policy", "0021_token_usage",
            "0022_decisiveness", "0023_app_version", "0024_node_pause",
            "0025_slot_phase", "0026_notice_ack_templates",
            "0027_tool_error_discipline_templates",
            "0028_review_dispatch_template",
            "0029_artifact_budget",
            "0030_read_scoping_templates",
            "0031_codex_queue_wake",
            "0032_codex_thread_id_capture",
            "0033_close_evidence_deadlock", "0034_reviewer_role",
            "0035_spawn_retry", "0036_signals_tick_slim_templates",
            "0037_inline_artifacts_delegation_batch_templates",
            "0038_directive_scoping_blocked_surface_templates",
            "0039_form_v2_review_subagent", "0040_v706_shutdown_sequence", "0041_cancel_human_order_forms_v2",
            "0042_agent_role_templates_v706",
            "0043_feature_v3_plan_review_gate",
            "0044_async_review_dispatch_template",
            "0045_v706_fix1_templates",
            "0046_phase_reference_cleanup",
            "0047_close_semantics",
            "0048_neutralize_template_codenames",
            "0049_feature_v4_plane_intake_charter",
            "0050_bugfix_review_v3_plane_intake_charter",
            "0051_cleanup_convention_templates_forms",
            "0052_review_wake_fail_route_spawn_boundary",
            "0053_instruction_parallel_review_missing_artifact",
            "0054_eta_wake_actor_handoff_token_category",
            "0055_project_notes_guidance_templates",
            "0056_supersede_report_artifact_templates",
            "0057_spawn_by_human_order_templates",
            "0058_prompt_audit_templates_forms",
            "0059_template_sync_repair",
        ]
        assert EXPECTED_TABLES <= _tables(engine)
        apply_seeds(engine, SEEDS_DIR)
    finally:
        engine.close()
