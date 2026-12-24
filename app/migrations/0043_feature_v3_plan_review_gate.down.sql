-- 0043 down: move incomplete v3 tasks back to v2 and remove the unused v3 row.
-- Delivered/cancelled tasks retain their recorded form version, so a rollback
-- fails closed if any such row already depends on v3.

UPDATE tasks
SET form_version = 2,
    step_id = CASE
        WHEN step_id LIKE 'feature-v3-%'
            THEN replace(step_id, 'feature-v3-', 'feature-v2-')
        ELSE step_id
    END,
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
WHERE form_id = 'feature'
  AND form_version = 3
  AND status NOT IN ('DELIVERED', 'CANCEL');

DELETE FROM forms
WHERE form_id = 'feature' AND form_version = 3;
