-- 0046: rewrite phase-name references that 0039/0041/0043 left behind.
--
-- Those migrations moved tasks (and their form_version) to the v2/v3 phase
-- vocabulary (section-3-1 -> code-review, manual-test -> smoke-test) but
-- rewrote ONLY tasks.phase. Rows agents had already declared against the
-- task -- claims, reviews, decisions, artifacts -- kept the old names, so
-- every join on phase name (claim gating, review-slot lookup, gate checks)
-- misses for those tasks. This migration re-aligns those references with
-- the task's CURRENT recorded form vocabulary, mirroring the CASE mapping
-- 0039/0041 used for tasks.
--
-- The join rides tasks.form_version so the rewrite cannot touch v0/v1
-- tasks (delivered/cancel keep the old vocabulary legitimately) and never
-- renames phases that remain valid in the vocabulary (code-review itself,
-- smoke-test itself, etc.).

UPDATE claims c
SET phase = CASE c.phase WHEN 'section-3-1' THEN 'code-review' WHEN 'manual-test' THEN 'smoke-test' ELSE c.phase END,
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
FROM tasks t
WHERE t.task_id = c.task_id
  AND t.form_id = 'feature' AND t.form_version >= 2
  AND c.phase IN ('section-3-1', 'manual-test');

UPDATE reviews r
SET phase = CASE r.phase WHEN 'section-3-1' THEN 'code-review' WHEN 'manual-test' THEN 'smoke-test' ELSE r.phase END,
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
FROM tasks t
WHERE t.task_id = r.task_id
  AND t.form_id = 'feature' AND t.form_version >= 2
  AND r.phase IN ('section-3-1', 'manual-test');

UPDATE decisions d
SET phase = CASE d.phase WHEN 'section-3-1' THEN 'code-review' WHEN 'manual-test' THEN 'smoke-test' ELSE d.phase END,
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
FROM tasks t
WHERE t.task_id = d.task_id
  AND t.form_id = 'feature' AND t.form_version >= 2
  AND d.phase IN ('section-3-1', 'manual-test');

UPDATE artifacts a
SET phase = CASE a.phase WHEN 'section-3-1' THEN 'code-review' WHEN 'manual-test' THEN 'smoke-test' ELSE a.phase END,
    updated_at = extract(epoch FROM now())::bigint,
    updated_by = 'system'
FROM tasks t
WHERE t.task_id = a.task_id
  AND t.form_id = 'feature' AND t.form_version >= 2
  AND a.phase IN ('section-3-1', 'manual-test');
