-- 0050 down: incomplete v3 tasks back to v2, remove v3 rows.
-- Delivered/cancelled tasks retain recorded version; rollback fails
-- closed if any such row depends on v3 (FK/unique as applicable).

UPDATE tasks
SET form_version = 2,
    step_id = CASE
        WHEN step_id LIKE '%-v3-%' THEN replace(step_id, '-v3-', '-v2-')
        ELSE step_id
    END,
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
WHERE form_id IN ('bugfix', 'snippet-review')
  AND form_version = 3
  AND status NOT IN ('DELIVERED', 'CANCEL');

DELETE FROM forms
WHERE form_id IN ('bugfix', 'snippet-review') AND form_version = 3;
