-- 0003_phase_status down: strip the per-phase status and restore the
-- old transition-table gate names.

UPDATE forms SET phases = (SELECT jsonb_agg(elem - 'status' ORDER BY ordinality) FROM jsonb_array_elements(phases) WITH ORDINALITY AS t(elem, ordinality)) WHERE form_id = 'feature' AND form_version = 0;
UPDATE forms SET phases = (SELECT jsonb_agg(elem - 'status' ORDER BY ordinality) FROM jsonb_array_elements(phases) WITH ORDINALITY AS t(elem, ordinality)) WHERE form_id = 'bugfix' AND form_version = 0;
UPDATE forms SET phases = (SELECT jsonb_agg(elem - 'status' ORDER BY ordinality) FROM jsonb_array_elements(phases) WITH ORDINALITY AS t(elem, ordinality)) WHERE form_id = 'snippet-review' AND form_version = 0;

UPDATE transitions SET gate = 'charter' WHERE gate = 'charter-gate' AND form_id IS NULL;
UPDATE transitions SET gate = 'impl-close' WHERE gate = 'section-3-1' AND form_id IS NULL;
