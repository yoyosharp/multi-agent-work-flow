UPDATE app_meta SET meta_value='7.0.6', updated_by='system' WHERE meta_key='app_version';
UPDATE agent_roles SET workflow_version='7.0.6', updated_by='system';
UPDATE agent_roles SET template=template||chr(10)||chr(10)||'Shutdown sequence (7.0.6): finish current atomic task/step only, write handoff (plane also successor note), clear wake cron, then heartbeat(held=true,handoff=...,successor_note=...) — app records handoff, sets node pause flag, removes registry row.', updated_by='system'
WHERE name IN ('plane','worker') AND template NOT LIKE '%Shutdown sequence (7.0.6)%';
