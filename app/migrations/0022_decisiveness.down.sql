-- 0022_decisiveness down: drop the ledger/attempt tables, the v1 form
-- rows (only where no task references them — a task recorded against
-- v1 blocks the rollback, by FK), and the slot_policy column.
DROP TABLE IF EXISTS slot_resolutions;
DROP TABLE IF EXISTS slot_attempts;
DELETE FROM forms WHERE form_version = 1
  AND NOT EXISTS (SELECT 1 FROM tasks
                  WHERE tasks.form_id = forms.form_id
                    AND tasks.form_version = forms.form_version);
ALTER TABLE forms DROP COLUMN IF EXISTS slot_policy;
