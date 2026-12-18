-- 0023_app_version — record the app version (v7.0.5).
--
-- v7.0.5 folds held fix round 5 (Codex hook schema .sh + .ps1, token
-- collector/panel, Summary redesign, pre-v7 leftover instruction) onto
-- the merged Windows adaptation, adds the Qn/Dn/Fn decisiveness
-- protocol via form migration v0 -> v1 (0022), and the Stitch board
-- baseline (status strip, pill dots, summary definition lists, dark
-- palette, decisiveness ledger).
UPDATE app_meta SET meta_value = '7.0.5', updated_by = 'system'
WHERE meta_key = 'app_version';
