-- 0029_artifact_budget — artifact-budget discipline (2026-12-21).
-- Every artifact is read by plane, reviewer, and next worker; bloat
-- taxes each read. Template fixes shape only (point first, evidence
-- by pointer, stated size budget, self-check, NOT-VERIFIED honesty)
-- with no hard size constants in the template; the mechanical check
-- in submit_artifact warns (never refuses) over the configured
-- artifact_budget_chars (global default seeded here, project row
-- overrides, charter line overrides both). Seeds carry same text.

UPDATE agent_roles
SET template = template || E'\n\nArtifact budget: every artifact is read by the plane, a reviewer, and the next worker, so write on point, not by bullet count. Point first — the first line is the verdict or decision; bullets support it, never substitute for it. Evidence by pointer, not dump — SHA/path/excerpt next to its claim (B2), verbatim gate tail only where B1 requires it; never paste whole files or logs an excerpt can prove. Cut any bullet that changes no decision and proves no claim; restatement and hedging are cut first. The charter (or the form, where it states one) names a size budget per artifact — the plane states it when chartering, the worker self-checks against it before submit_artifact and trims before submitting, not after. submit_artifact warns when an artifact exceeds the configured budget (artifact_budget_chars, project row overrides global; a charter line `artifact_budget_chars: <n>` overrides both): the warning is not a refusal — trim and resubmit, or keep the size only when the evidence load genuinely requires it and say so in the artifact. Gaps are marked NOT-VERIFIED, never padded around.',
    updated_by = 'system'
WHERE name IN ('plane', 'worker')
  AND template NOT LIKE '%Artifact budget: every artifact is read%';

INSERT INTO config (config_key, scope, project_id, config_value,
                    created_at, created_by, updated_at, updated_by)
SELECT 'artifact_budget_chars', 'global', NULL, '8000',
       COALESCE((SELECT MAX(updated_at) FROM config), 0), 'system',
       COALESCE((SELECT MAX(updated_at) FROM config), 0), 'system'
WHERE NOT EXISTS (
    SELECT 1 FROM config
    WHERE scope = 'global' AND project_id IS NULL
      AND config_key = 'artifact_budget_chars'
);
