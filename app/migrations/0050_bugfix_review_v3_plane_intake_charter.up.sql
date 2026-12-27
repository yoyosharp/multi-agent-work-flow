-- 0050: bugfix v3 + snippet-review v3, intake/charter plane-owned.
-- Same correction as feature v4 (0049): the worker has no context at
-- intake/charter; the plane gathers requirement/report/scope + context
-- and prepares the charter, then the worker reads prepared requirements.
-- v2 rows stay immutable; incomplete v2 tasks move to v3, delivered and
-- cancelled tasks keep their recorded form version.

INSERT INTO forms (form_id, form_version, schema_version, phases, gates, artifacts,
                   charter_requirements, done_criteria, carve_outs, slot_policy,
                   created_at, created_by, updated_at, updated_by)
SELECT
    form_id,
    3,
    schema_version,
    (
        SELECT jsonb_agg(
            jsonb_set(
                CASE
                    WHEN item->>'phase' = 'intake' THEN
                        jsonb_set(
                            jsonb_set(item, '{actor}', '"plane"'::jsonb, true),
                            '{task}',
                            '"Execute intake: gather bug report + context; submit intake.md."'::jsonb,
                            true
                        )
                    WHEN item->>'phase' = 'charter' AND form_id = 'bugfix' THEN
                        jsonb_set(
                            jsonb_set(item, '{actor}', '"plane"'::jsonb, true),
                            '{task}',
                            '"Execute charter: prepare brief-impl.md + the full charter in task.goal."'::jsonb,
                            true
                        )
                    WHEN item->>'phase' = 'charter' THEN
                        jsonb_set(
                            jsonb_set(item, '{actor}', '"plane"'::jsonb, true),
                            '{task}',
                            '"Execute charter: prepare brief-review.md with provided scope + question."'::jsonb,
                            true
                        )
                    ELSE item
                END,
                '{step_id}',
                to_jsonb(replace(item->>'step_id', '-v2-', '-v3-')),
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
WHERE form_id IN ('bugfix', 'snippet-review') AND form_version = 2
ON CONFLICT (form_id, form_version) DO NOTHING;

UPDATE tasks
SET form_version = 3,
    step_id = CASE
        WHEN step_id LIKE '%-v2-%' THEN replace(step_id, '-v2-', '-v3-')
        ELSE step_id
    END,
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
WHERE form_id IN ('bugfix', 'snippet-review')
  AND form_version = 2
  AND status NOT IN ('DELIVERED', 'CANCEL');

-- Release worker claims on the now plane-owned intake/charter phases.
UPDATE claims c
SET status = 'RELEASED',
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
FROM tasks t
WHERE c.task_id = t.task_id
  AND t.form_id IN ('bugfix', 'snippet-review')
  AND t.form_version = 3
  AND c.phase IN ('intake', 'charter')
  AND c.status IN ('DECLARED', 'EXECUTING');
