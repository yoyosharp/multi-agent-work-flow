-- 0027_tool_error_discipline_templates — instruction polish (2026-12-21).
--
-- Tool errors now carry the correct use + an example call, and every
-- tool description carries one example. Plane/worker/scoper templates
-- gain the discipline: retry from the error message, ask via Qn if
-- unclear, never reverse-engineer the contract from app source/seeds/DB.
-- Seeds carry the same templates for fresh installs.

UPDATE agent_roles
SET template = template || E'\n\nTool errors: retry from the error message — it names the correct use and an example call. If still unclear, ask via Qn (ask_qa / the plane / the human). Never read app source, seeds, or the DB to reverse-engineer a tool contract; the tools and their error messages are the contract.',
    updated_by = 'system'
WHERE name IN ('plane', 'worker', 'scoper')
  AND template NOT LIKE '%reverse-engineer a tool contract%';
