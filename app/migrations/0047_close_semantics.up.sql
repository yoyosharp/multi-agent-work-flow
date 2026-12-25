-- 0047: close-semantics declarations for the smoke-test phase (T1a
-- integrity incident, 2026-12-25).
--
-- The incident: a fabricated smoke-test close passed every check because
-- (a) manual-test-evidence.md was declared required:false — the close set
-- was vacuous; (b) the only required row artifact (manual-testing.md) was
-- satisfiable by the human's CAMPAIGN go-decision at authorization time.
--
-- Enforcement (verdict discrimination, temporal scoping) lives in code
-- (workflow_app/closeproof.py, plane.py, human.py). This migration
-- carries only the DECLARATION half: the evidence document becomes a
-- conditional close product — required when the campaign ran (the
-- question gate resolved CAMPAIGN), not required when it was waived.
-- The code reads this via closeproof/close_doc_set; the required_when
-- marker documents the intent in the form row itself.
--
-- jsonb_set on the artifacts TEXT column: parse, patch, re-serialize.

UPDATE forms
SET artifacts = (
    SELECT jsonb_pretty(jsonb_agg(
        CASE WHEN elem->>'name' = 'manual-test-evidence.md'
             THEN elem || '{"required_when": {"gate": "smoke-test-question", "verdict": "CAMPAIGN"}}'::jsonb
             ELSE elem END
        ORDER BY ord
    ))
    FROM jsonb_array_elements(artifacts::jsonb) WITH ORDINALITY AS t(elem, ord)
)
WHERE form_id = 'feature' AND form_version = 3;
