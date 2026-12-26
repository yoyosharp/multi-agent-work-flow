-- 0051: neutral delivery convention + template cleanup.
-- New form versions feature v5 / bugfix v4 / snippet-review v4; existing
-- tasks keep recorded version. Delivery convention moves to charter/skill
-- pointer; test-commits replaces TEST_-commits (code accepts both).
INSERT INTO forms (form_id, form_version, schema_version, phases, gates, artifacts,
                   charter_requirements, done_criteria, carve_outs, slot_policy,
                   created_at, created_by, updated_at, updated_by)
SELECT form_id,
       CASE form_id WHEN 'feature' THEN 5 ELSE 4 END,
       schema_version,
       replace(replace(replace(phases::text,'TEST_-commits','test-commits'),
         '-v4-','-v5-'),'-v3-','-v4-'),
       replace(replace(replace(replace(gates::text,
         'cherry-pick pre-flight','delivery pre-flight'),
         'cherry-pick-only, TEST_ excluded (human may pick himself; ancestry verified + delivery-side reconciliation recorded)',
         'delivery per project convention; ancestry/reconciliation recorded where convention requires'),
         'nothing to cherry-pick','no delivery commits'),'TEST_','test '),
       replace(artifacts::text,'TEST_-commits','test-commits'),
       charter_requirements,
       replace(replace(replace(replace(done_criteria::text,
         'individual cherry-picks of non-TEST_ commits onto delivery branch',
         'delivery per project convention named in charter/skill pointer'),
         'cherry-picked non-TEST_ commits on delivery branch (human-run picks allowed + reconciled)',
         'delivery per project convention named in charter/skill pointer'),
         'nothing to cherry-pick (zero commits)','no delivery commits'),
         'TEST_ verified green','test commits verified green'),
       carve_outs, slot_policy,
       extract(epoch FROM now())::bigint,'system',
       extract(epoch FROM now())::bigint,'system'
FROM forms
WHERE (form_id='feature' AND form_version=4)
   OR (form_id IN ('bugfix','snippet-review') AND form_version=3)
ON CONFLICT (form_id, form_version) DO NOTHING;

UPDATE agent_roles SET template =
 replace(replace(replace(replace(replace(template,
  'Anchors B1-B6 bind you (and every worker you spawn). CLOSE needs B1-B5 evidence, token verification, and hash-chaining; ANCHOR-FAIL closes nothing.',
  'Evidence anchors bind you: close needs declared evidence by pointer (SHA/path/excerpt).'),
  'The pipeline and the gates: the 14-step pipeline order, the 4 human gates. DONE needs a manual-testing verdict or a human-signed WAIVE (you never waive). Delivery is a plane-prepared cherry-pick of non-TEST_ commits individually, never fast-forward merge, after the pre-flight, with the human''s one decision.',
  'The pipeline and gates come from the task''s form (phases, actors, gates, done criteria) — read the recorded form version, never assume a fixed pipeline. DONE needs the form''s smoke-test verdict or a human-signed WAIVE (you never waive). Delivery follows the project convention named in the charter/skill pointer, after pre-flight, with the human''s one decision.'),
  'RELEASED / STALE / CHALLENGED / REVOKED','RELEASED / STALE / REVOKED'),
  'TEST_-shape checklist','Test-commit shape checklist'),
  'ON_STALE tasks are parked:','ON_STALE is the parked override status:'),
 updated_at=extract(epoch FROM now())::bigint, updated_by='system'
WHERE name='plane';
