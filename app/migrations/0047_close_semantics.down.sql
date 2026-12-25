-- 0047 down: strip the required_when declaration marker (the code path
-- it documents is removed with the patch; reverting the declaration
-- alone neither re-enables nor disables enforcement).
UPDATE forms
SET artifacts = (
    SELECT jsonb_pretty(jsonb_agg(elem - 'required_when' ORDER BY ord))
    FROM jsonb_array_elements(artifacts::jsonb) WITH ORDINALITY AS t(elem, ord)
)
WHERE form_id = 'feature' AND form_version = 3;
