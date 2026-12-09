-- 0008_scenarios — the scenario suite table (Phase 8).
--
-- The scenario suite (Layer 1 Q1): synthetic tasks through the transition
-- tool before any live task runs — legal transitions allowed, illegal
-- refused — like v6's eval. The scenarios are data, seeded from
-- seeds/scenarios.json (idempotent, ON CONFLICT DO NOTHING) and run by
-- `workflow-app eval` and by `migrate` after seeding (the pre-live form
-- validation). The table is named `scenarios`, not `usecases`: the
-- functional-requirements use case table (v7-usecases.md) is a design
-- artifact and explicitly not a runtime table, so the name stays free of
-- that collision.
--
-- A move is one attempted transition on the synthetic task:
--   phase     — the target phase name, or NULL for a status-only move
--   to_status — the target status for a status-only move (CANCEL)
--   evidence  — the evidence string passed to transition (the CR for a
--               reopen, the human order for a cancel), or NULL
--   expect    — "allowed" or "refused"
--   setup     — what the runner satisfies on the LEAVING phase before the
--               attempt: "full" (gate + required artifacts), "none",
--               "gate-only", "artifacts-only"
--   note      — human-readable note for the move
CREATE TABLE scenarios (
    scenario_id varchar PRIMARY KEY,
    form_id varchar NOT NULL,
    form_version int,
    description text NOT NULL,
    moves jsonb NOT NULL,
    created_at timestamp NOT NULL DEFAULT now()
);
