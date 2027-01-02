"""Seed applier — loads the seed data at install (and re-applies it on upgrade).

Design (§2.1): the install command connects, creates the schema, runs
migrations, registers the node, and seeds (form registry, etc.). Seeds are
idempotent: re-applying them changes nothing (INSERT ... ON CONFLICT DO
NOTHING), so a live-tuned value is never overwritten by a re-seed. The one
exception is agent_roles: role templates are package-owned and change by
migration only, so the seed is authoritative and re-applying it syncs a
diverged DB template back to the shipped text (2027-01-02 defect: 0058's
replace() chain silently no-matched a diverged live template, and
DO NOTHING seeding could not repair it).

Forms are validated (workflow_app.forms) before they are inserted — the
migration-time validation the design requires. A form that fails validation
aborts the whole seed run; nothing is half-applied.
"""

from __future__ import annotations

import hashlib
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


def template_sha256(template: str) -> str:
    return hashlib.sha256(template.encode("utf-8")).hexdigest()


def seed_agent_roles(engine: Engine, seeds_dir: Path) -> int:
    """Authoritative template sync: seed wins on conflict.

    created_at/created_by are preserved; only template,
    workflow_version and the updated_* audit pair move.
    """
    data = _load_json(seeds_dir / "agent_roles.json")
    count = 0
    for role in data["agent_roles"]:
        now = now_epoch()
        engine.execute(
            """INSERT INTO agent_roles
                   (name, template, workflow_version, created_at,
                    created_by, updated_at, updated_by)
               VALUES (%s, %s, %s, %s, 'system', %s, 'system')
               ON CONFLICT (name) DO UPDATE
               SET template = EXCLUDED.template,
                   workflow_version = EXCLUDED.workflow_version,
                   updated_at = EXCLUDED.updated_at,
                   updated_by = 'system'""",
            (role["name"], role["template"], role["version"], now, now),
        )
        count += 1
    return count


def agent_role_template_drift(
        engine: Engine, seeds_dir: Path) -> list[dict[str, str | None]]:
    """Roles whose DB template hash differs from the seed hash.

    Empty list = in sync. A missing row counts as drift.
    """
    data = _load_json(seeds_dir / "agent_roles.json")
    drift: list[dict[str, str | None]] = []
    for role in data["agent_roles"]:
        row = engine.fetchone(
            "SELECT template, workflow_version FROM agent_roles "
            "WHERE name = %s", (role["name"],))
        seed_hash = template_sha256(role["template"])
        db_hash = template_sha256(row["template"]) if row else None
        if db_hash != seed_hash:
            drift.append({
                "name": role["name"],
                "db_sha256": db_hash,
                "seed_sha256": seed_hash,
                "db_workflow_version":
                    row.get("workflow_version") if row else None,
                "seed_workflow_version": role["version"],
            })
    return drift


def verify_agent_role_templates(engine: Engine, seeds_dir: Path) -> None:
    """Fail loudly when a DB template is not the shipped seed text."""
    drift = agent_role_template_drift(engine, seeds_dir)
    if drift:
        detail = "; ".join(
            f"{d['name']}: db {str(d['db_sha256'])[:12]} != "
            f"seed {str(d['seed_sha256'])[:12]}" for d in drift)
        raise ValueError(
            f"agent_roles template drift ({detail}) — DB templates are "
            "package-owned; re-run `workflow-app update` to sync them "
            "from seeds/agent_roles.json")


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
