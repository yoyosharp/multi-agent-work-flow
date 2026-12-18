"""Seed applier — loads the seed data at install (and re-applies it on upgrade).

Design (§2.1): the install command connects, creates the schema, runs
migrations, registers the node, and seeds (form registry, etc.). Seeds are
idempotent: re-applying them changes nothing (INSERT ... ON CONFLICT DO
NOTHING), so a live-tuned value is never overwritten by a re-seed.

Forms are validated (workflow_app.forms) before they are inserted — the
migration-time validation the design requires. A form that fails validation
aborts the whole seed run; nothing is half-applied.
"""

from __future__ import annotations

import json
from pathlib import Path

from workflow_app.db import Engine, now_epoch, use_actor
from workflow_app.forms import validate_form, validate_status_path

DEFAULT_SEEDS_DIR = Path(__file__).resolve().parent.parent.parent / "seeds"


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def seed_forms(engine: Engine, seeds_dir: Path) -> int:
    data = _load_json(seeds_dir / "forms.json")
    count = 0
    for form in data["forms"]:
        validate_form(form)
        with engine.transaction():
            engine.execute(
                """INSERT INTO forms
                   (form_id, form_version, schema_version, phases, gates, artifacts,
                    charter_requirements, done_criteria, carve_outs, slot_policy,
                    created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (form_id, form_version) DO NOTHING""",
                (
                    form["form_id"],
                    form.get("form_version", 0),
                    form.get("schema_version", 1),
                    json.dumps(form.get("phases", [])),
                    json.dumps(form.get("gates", [])),
                    json.dumps(form.get("artifacts", [])),
                    json.dumps(form.get("charter_requirements", [])),
                    json.dumps(form.get("done_criteria", {})),
                    json.dumps(form.get("carve_outs", [])),
                    json.dumps(form.get("slot_policy", {})),
                    now_epoch(),
                ),
            )
        count += 1
    return count


def seed_transitions(engine: Engine, seeds_dir: Path) -> int:
    data = _load_json(seeds_dir / "transitions.json")
    count = 0
    for row in data["transitions"]:
        engine.execute(
            """INSERT INTO transitions (form_id, form_version, from_status, to_status, gate, created_at)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT DO NOTHING""",
            (row.get("form_id"), row.get("form_version"), row["from_status"], row["to_status"], row.get("gate"), now_epoch()),
        )
        count += 1
    return count


def seed_agent_roles(engine: Engine, seeds_dir: Path) -> int:
    data = _load_json(seeds_dir / "agent_roles.json")
    count = 0
    for role in data["agent_roles"]:
        engine.execute(
            """INSERT INTO agent_roles (name, template, workflow_version, created_at)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT (name) DO NOTHING""",
            (role["name"], role["template"], role["version"], now_epoch()),
        )
        count += 1
    return count


def seed_config(engine: Engine, seeds_dir: Path) -> int:
    data = _load_json(seeds_dir / "config.json")
    count = 0
    for row in data["config"]:
        engine.execute(
            """INSERT INTO config (config_key, scope, project_id, config_value, updated_at)
               VALUES (%s, %s, %s, %s, %s)
               ON CONFLICT DO NOTHING""",
            (row["config_key"], row["scope"], row.get("project_id"), json.dumps(row["config_value"]), now_epoch()),
        )
        count += 1
    return count


def seed_guard_policy(engine: Engine, seeds_dir: Path) -> int:
    data = _load_json(seeds_dir / "guard_policy.json")
    count = 0
    for row in data["guard_policy"]:
        engine.execute(
            """INSERT INTO guard_policy (name, rule, changed_by, changed_at)
               SELECT %s, %s, %s, %s
               WHERE NOT EXISTS (SELECT 1 FROM guard_policy WHERE name = %s)""",
            (row["name"], json.dumps(row["rule"]), row.get("changed_by", "human"), now_epoch(), row["name"]),
        )
        count += 1
    return count


def seed_scenarios(engine: Engine, seeds_dir: Path) -> int:
    """Load seeds/scenarios.json (idempotent)."""
    from workflow_app.eval import seed_scenarios as _seed_scenarios

    return _seed_scenarios(engine, seeds_dir)


def apply_seeds(engine: Engine, seeds_dir: Path | None = None) -> dict[str, int]:
    """Apply all seed files in dependency order. Returns {kind: rows attempted}.

    The status-path check (decision #14) runs after the forms and the
    transitions are loaded: each form's implied status sequence must be a
    legal path through the transition table.
    """
    use_actor("system")
    seeds_dir = seeds_dir or DEFAULT_SEEDS_DIR
    counts = {
        "forms": seed_forms(engine, seeds_dir),
        "transitions": seed_transitions(engine, seeds_dir),
        "agent_roles": seed_agent_roles(engine, seeds_dir),
        "config": seed_config(engine, seeds_dir),
        "guard_policy": seed_guard_policy(engine, seeds_dir),
        "scenarios": seed_scenarios(engine, seeds_dir),
    }
    data = _load_json(seeds_dir / "forms.json")
    for form in data["forms"]:
        validate_status_path(engine, form)
    return counts
