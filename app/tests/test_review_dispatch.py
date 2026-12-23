"""Review-dispatch skeleton tests (2026-12-21).

Plan-review investigation: an unbounded brief ran 61 min / 60 calls
with no voluntary finish. The plane template now fixes the dispatch
shape (budget line, self-checkout, two passes, claim-scoped depth,
extension protocol, wake suppression, task sizing) with NO hard
budget values — the plane derives and states the numeric budget
per brief.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]

CLAUSES = (
    "Review dispatch: when you dispatch a review subagent",
    "Budget line — a numeric tool-call budget and a numeric time budget",
    "No budget line = do not dispatch",
    "Self-checkout clause",
    "marked NOT-VERIFIED with a confidence label",
    "Two passes",
    "harvested at any moment",
    "Claim-scoped depth",
    "never a new search",
    "Extension protocol",
    "never extends its own budget silently",
    "do not burn wake ticks re-reading unchanged state",
    "smaller tasks cover less check surface",
    "signal to split the task, not raise the budget",
)


def _templates() -> dict[str, str]:
    seeds = json.loads((APP_DIR / "seeds" / "agent_roles.json").read_text())
    return {r["name"]: r["template"] for r in seeds["agent_roles"]}


def test_review_dispatch_skeleton_in_plane_seed_only():
    templates = _templates()
    for clause in CLAUSES:
        assert clause in templates["plane"], clause
    for role in ("worker", "helper", "scoper"):
        assert "Review dispatch:" not in templates[role], role


def test_review_dispatch_no_hard_budget_values():
    plane = _templates()["plane"]
    block = plane[plane.index("Review dispatch:"):]
    # No numeric budget/time constants or tiers in the template;
    # list numbering and Pass 1/2 are shape, not values.
    assert not re.search(r"\d+\s*(tool calls|minutes|min\b)", block)
    assert "15/30/45" not in block


def test_review_dispatch_skeleton_in_migration_0028():
    up = (APP_DIR / "migrations"
          / "0028_review_dispatch_template.up.sql").read_text()
    down = (APP_DIR / "migrations"
            / "0028_review_dispatch_template.down.sql").read_text()
    for clause in CLAUSES:
        # SQL escapes the apostrophe in "task's"; normalise before check.
        assert clause.replace("'", "''") in up, clause
        assert clause.replace("'", "''") in down, clause
    assert "NOT LIKE '%Review dispatch:" in up  # idempotent append
