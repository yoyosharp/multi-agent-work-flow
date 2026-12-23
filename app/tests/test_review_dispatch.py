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

# Slimmed mechanical clauses (2026-12-23, fix-plan C12; migration 0036).
CLAUSES = (
    "Review dispatch: the brief MUST contain, in order",
    "numeric tool-call + time budgets",
    "no budget line = do not dispatch",
    "Self-checkout",
    "NOT-VERIFIED with confidence",
    "Two passes",
    "Never end a turn on a progress note",
    "Claim-scoped depth",
    "no adjacent-code audit",
    "Extension:",
    "never extends silently",
    "do not re-read unchanged state on ticks",
    "split so each review fits a light budget",
    "a large budget derivation means split, not raise",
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
    # Bound the block at the next template section (reviewer role /
    # ladder ascent carry their own minute values, not review budgets).
    block = plane[plane.index("Review dispatch:"):]
    for marker in ("\n\nReviewer role:", "\n\nLadder ascent"):
        if marker in block:
            block = block[:block.index(marker)]
    # No numeric budget/time constants or tiers in the template;
    # list numbering and Pass 1/2 are shape, not values.
    assert not re.search(r"\d+\s*(tool calls|minutes|min\b)", block)
    assert "15/30/45" not in block


def test_review_dispatch_skeleton_in_migration_0028():
    up = (APP_DIR / "migrations"
          / "0028_review_dispatch_template.up.sql").read_text()
    down = (APP_DIR / "migrations"
            / "0028_review_dispatch_template.down.sql").read_text()
    assert "NOT LIKE '%Review dispatch:" in up  # idempotent append
    # Slimmed clauses ride migration 0036 (up installs, down searches).
    up36 = (APP_DIR / "migrations"
            / "0036_signals_tick_slim_templates.up.sql").read_text()
    down36 = (APP_DIR / "migrations"
              / "0036_signals_tick_slim_templates.down.sql").read_text()
    for clause in CLAUSES:
        assert clause in up36, clause
        assert clause in down36, clause
