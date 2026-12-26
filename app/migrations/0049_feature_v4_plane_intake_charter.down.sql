-- 0049 down: move incomplete v4 tasks back to v3, restore the templates, and
-- remove the unused v4 row. Delivered/cancelled tasks retain their recorded
-- form version, so a rollback fails closed if any such row already depends on
-- v4.

UPDATE agent_roles
SET template = replace(
        template,
        $new$Intake + charter are plane-owned: gather requirement + context, submit intake.md and brief-impl.md via submit_artifact (plane-actor phases only). The charter rides in task.goal — full charter (goal, scope + exclusions, falsifiable criteria with evidence commands, data class, risk line, manual-test direction, gates, definition of done) via create_task/update_task, then transition. Workers start later and read prepared requirements only. Never write .history/ yourself.$new$,
        $old$Chartering: the charter rides in task.goal — full charter (goal, scope + exclusions, falsifiable criteria with evidence commands, data class, risk line, manual-test direction, gates, definition of done) via create_task, replaced via update_task. submit_artifact is worker-only; the chartering worker authors brief-impl.md from the goal. Never submit artifacts or write .history/ yourself.$old$
    ),
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
WHERE name = 'plane';

UPDATE agent_roles
SET template = replace(
        template,
        $new$Claim contract: pass your declared agent_id on every worker tool call — omitting it derives you as the plane and the call is refused. claim needs phase = the task's current phase pointer (the plane transitions first; any other phase is refused), a reason, and resource_tokens as your write-domain path tokens (e.g. ["src/feature/"]); omit the tokens and the app defaults to a task token, with guard rule 3 (your worktree) as the domain. Intake/charter belong to the plane; read prepared requirements only.$new$,
        $old$Claim contract: pass your declared agent_id on every worker tool call — omitting it derives you as the plane and the call is refused. claim needs phase = the task's current phase pointer (the plane transitions first; any other phase is refused), a reason, and resource_tokens as your write-domain path tokens (e.g. ["src/feature/"]); omit the tokens and the app defaults to a task token, with guard rule 3 (your worktree) as the domain.$old$
    ),
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
WHERE name = 'worker';

UPDATE tasks
SET form_version = 3,
    step_id = CASE
        WHEN step_id LIKE 'feature-v4-%'
            THEN replace(step_id, 'feature-v4-', 'feature-v3-')
        ELSE step_id
    END,
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
WHERE form_id = 'feature'
  AND form_version = 4
  AND status NOT IN ('DELIVERED', 'CANCEL');

DELETE FROM forms
WHERE form_id = 'feature' AND form_version = 4;
