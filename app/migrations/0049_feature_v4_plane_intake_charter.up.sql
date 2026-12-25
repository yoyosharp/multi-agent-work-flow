-- 0049: add feature form v4 so intake + charter are plane-owned.
--
-- v3 put intake and charter on the worker, but the worker has no context
-- there: the plane gathers requirement + context and prepares the charter,
-- then the worker reads the prepared requirements. Keep v3 immutable
-- (granted tasks record their form version) and publish the fix as v4.
-- Incomplete v3 tasks move to v4; delivered and cancelled tasks keep their
-- recorded form version.

INSERT INTO forms (form_id, form_version, schema_version, phases, gates, artifacts,
                   charter_requirements, done_criteria, carve_outs, slot_policy,
                   created_at, created_by, updated_at, updated_by)
SELECT
    'feature',
    4,
    schema_version,
    (
        SELECT jsonb_agg(
            jsonb_set(
                CASE
                    WHEN item->>'phase' = 'intake' THEN
                        jsonb_set(
                            jsonb_set(item, '{actor}', '"plane"'::jsonb, true),
                            '{task}',
                            '"Execute intake: gather requirement + context; submit intake.md."'::jsonb,
                            true
                        )
                    WHEN item->>'phase' = 'charter' THEN
                        jsonb_set(
                            jsonb_set(item, '{actor}', '"plane"'::jsonb, true),
                            '{task}',
                            '"Execute charter: prepare brief-impl.md + the full charter in task.goal."'::jsonb,
                            true
                        )
                    ELSE item
                END,
                '{step_id}',
                to_jsonb(replace(item->>'step_id', 'feature-v3-', 'feature-v4-')),
                true
            )
            ORDER BY ord
        )::text
        FROM jsonb_array_elements(phases::jsonb) WITH ORDINALITY AS entries(item, ord)
    ),
    gates,
    artifacts,
    charter_requirements,
    done_criteria,
    carve_outs,
    slot_policy,
    extract(epoch FROM now())::bigint,
    'system',
    extract(epoch FROM now())::bigint,
    'system'
FROM forms
WHERE form_id = 'feature' AND form_version = 3
ON CONFLICT (form_id, form_version) DO NOTHING;

UPDATE tasks
SET form_version = 4,
    step_id = CASE
        WHEN step_id LIKE 'feature-v3-%'
            THEN replace(step_id, 'feature-v3-', 'feature-v4-')
        ELSE step_id
    END,
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
WHERE form_id = 'feature'
  AND form_version = 3
  AND status NOT IN ('DELIVERED', 'CANCEL');

-- A worker holding a claim on the now plane-owned intake/charter phase can
-- no longer act there; release it so the plane owns the phase.
UPDATE claims c
SET status = 'RELEASED',
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
FROM tasks t
WHERE c.task_id = t.task_id
  AND t.form_id = 'feature'
  AND t.form_version = 4
  AND c.phase IN ('intake', 'charter')
  AND c.status IN ('DECLARED', 'EXECUTING');

-- The plane owns intake + charter and submits the prepared artifacts before
-- a worker starts. Rewrite the two role templates in place (replace is a
-- no-op when the DB already carries the new text).
UPDATE agent_roles
SET template = replace(
        template,
        $old$Chartering: the charter rides in task.goal — full charter (goal, scope + exclusions, falsifiable criteria with evidence commands, data class, risk line, manual-test direction, gates, definition of done) via create_task, replaced via update_task. submit_artifact is worker-only; the chartering worker authors brief-impl.md from the goal. Never submit artifacts or write .history/ yourself.$old$,
        $new$Intake + charter are plane-owned: gather requirement + context, submit intake.md and brief-impl.md via submit_artifact (plane-actor phases only). The charter rides in task.goal — full charter (goal, scope + exclusions, falsifiable criteria with evidence commands, data class, risk line, manual-test direction, gates, definition of done) via create_task/update_task, then transition. Workers start later and read prepared requirements only. Never write .history/ yourself.$new$
    ),
    workflow_version = '7.0.6',
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
WHERE name = 'plane';

UPDATE agent_roles
SET template = replace(
        template,
        $old$Claim contract: pass your declared agent_id on every worker tool call — omitting it derives you as the plane and the call is refused. claim needs phase = the task's current phase pointer (the plane transitions first; any other phase is refused), a reason, and resource_tokens as your write-domain path tokens (e.g. ["src/feature/"]); omit the tokens and the app defaults to a task token, with guard rule 3 (your worktree) as the domain.$old$,
        $new$Claim contract: pass your declared agent_id on every worker tool call — omitting it derives you as the plane and the call is refused. claim needs phase = the task's current phase pointer (the plane transitions first; any other phase is refused), a reason, and resource_tokens as your write-domain path tokens (e.g. ["src/feature/"]); omit the tokens and the app defaults to a task token, with guard rule 3 (your worktree) as the domain. Intake/charter belong to the plane; read prepared requirements only.$new$
    ),
    workflow_version = '7.0.6',
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
WHERE name = 'worker';
