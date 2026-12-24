-- down: drop pending/anchor columns; form remap not reversed (recorded)
DROP TABLE IF EXISTS pending_items;
ALTER TABLE reviews DROP COLUMN IF EXISTS base_commit;
ALTER TABLE reviews DROP COLUMN IF EXISTS head_commit;
ALTER TABLE reviews DROP COLUMN IF EXISTS step_id;
ALTER TABLE reviews DROP COLUMN IF EXISTS previous_review_id;
ALTER TABLE reviews DROP COLUMN IF EXISTS run_id;
ALTER TABLE reviews DROP COLUMN IF EXISTS parent_plane;
ALTER TABLE tasks DROP COLUMN IF EXISTS step_id;
