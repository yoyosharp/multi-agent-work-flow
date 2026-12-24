-- 0043: add feature form v3 so plan-review runs before human plan approval.
--
-- v2 carried plan-approval from the pre-review form onto plan and plan-review.
-- Leaving plan therefore demanded a released human decision before the review
-- subagent could run. Keep v2 immutable (granted tasks record their form
-- version) and publish the fix as v3. Incomplete v2 tasks move to v3; delivered
-- and cancelled tasks keep their recorded form version.

INSERT INTO forms (form_id, form_version, schema_version, phases, gates, artifacts,
                   charter_requirements, done_criteria, carve_outs, slot_policy,
                   created_at, created_by, updated_at, updated_by)
SELECT
    'feature',
    3,
    schema_version,
    (
        SELECT jsonb_agg(
            jsonb_set(
                CASE
                    WHEN item->>'phase' IN ('plan', 'plan-review')
                        THEN jsonb_set(item, '{gate}', '"plan-review"'::jsonb, true)
                    ELSE item
                END,
                '{step_id}',
                to_jsonb(replace(item->>'step_id', 'feature-v2-', 'feature-v3-')),
                true
            )
            ORDER BY ord
        )::text
        FROM jsonb_array_elements(phases::jsonb) WITH ORDINALITY AS entries(item, ord)
    ),
    (
        (gates::jsonb || '[{"condition":"review-subagent plan review PASS","gate":"plan-review","type":"plane check","verdicts":["PASS","FAIL"]}]'::jsonb)::text
    ),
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
WHERE form_id = 'feature' AND form_version = 2
ON CONFLICT (form_id, form_version) DO NOTHING;

UPDATE tasks
SET form_version = 3,
    step_id = CASE
        WHEN step_id LIKE 'feature-v2-%'
            THEN replace(step_id, 'feature-v2-', 'feature-v3-')
        ELSE step_id
    END,
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
WHERE form_id = 'feature'
  AND form_version = 2
  AND status NOT IN ('DELIVERED', 'CANCEL');
