-- Down: remove the tool-error discipline paragraph (0027).
UPDATE agent_roles
SET template = replace(
        template,
        E'\n\nTool errors: retry from the error message — it names the correct use and an example call. If still unclear, ask via Qn (ask_qa / the plane / the human). Never read app source, seeds, or the DB to reverse-engineer a tool contract; the tools and their error messages are the contract.',
        ''),
    updated_by = 'system'
WHERE name IN ('plane', 'worker', 'scoper');
