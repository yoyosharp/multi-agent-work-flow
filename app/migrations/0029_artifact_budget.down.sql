-- Down: remove the artifact-budget block and config default (0029).
UPDATE agent_roles
SET template = replace(template, E'\n\nArtifact budget: every artifact is read by the plane, a reviewer, and the next worker, so write on point, not by bullet count. Point first — the first line is the verdict or decision; bullets support it, never substitute for it. Evidence by pointer, not dump — SHA/path/excerpt next to its claim (B2), verbatim gate tail only where B1 requires it; never paste whole files or logs an excerpt can prove. Cut any bullet that changes no decision and proves no claim; restatement and hedging are cut first. The charter (or the form, where it states one) names a size budget per artifact — the plane states it when chartering, the worker self-checks against it before submit_artifact and trims before submitting, not after. submit_artifact warns when an artifact exceeds the configured budget (artifact_budget_chars, project row overrides global; a charter line `artifact_budget_chars: <n>` overrides both): the warning is not a refusal — trim and resubmit, or keep the size only when the evidence load genuinely requires it and say so in the artifact. Gaps are marked NOT-VERIFIED, never padded around.', ''),
    updated_by = 'system'
WHERE name IN ('plane', 'worker');

DELETE FROM config
WHERE scope = 'global' AND project_id IS NULL
  AND config_key = 'artifact_budget_chars';
