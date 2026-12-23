-- 0024_node_pause down: drop the pause flag and the held report column.
ALTER TABLE agents DROP COLUMN IF EXISTS held_at;
ALTER TABLE nodes DROP COLUMN IF EXISTS paused_by;
ALTER TABLE nodes DROP COLUMN IF EXISTS paused_at;
ALTER TABLE nodes DROP COLUMN IF EXISTS paused;
