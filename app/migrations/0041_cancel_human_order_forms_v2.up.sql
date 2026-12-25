-- cancel human-order override + bugfix/review v2 remap not-delivered
INSERT INTO transitions (form_id,form_version,from_status,to_status,gate,created_at,created_by,updated_at,updated_by)
SELECT NULL,NULL,a,'CANCEL','human-order',extract(epoch FROM now())::bigint,'system',extract(epoch FROM now())::bigint,'system'
FROM (VALUES ('WAITING_FOR_REVIEW'),('DELIVERED'),('ON_STALE')) v(a)
WHERE NOT EXISTS (SELECT 1 FROM transitions t WHERE t.form_id IS NULL AND t.from_status=v.a AND t.to_status='CANCEL');
UPDATE tasks SET phase=CASE phase WHEN 'section-3-1' THEN 'code-review' WHEN 'manual-test' THEN 'smoke-test' ELSE phase END,
 status=CASE WHEN status='IN_REVIEW' THEN 'WAITING_FOR_REVIEW' ELSE status END, form_version=2, updated_by='system'
WHERE form_id IN ('bugfix','snippet-review') AND form_version IN (0,1) AND status NOT IN ('DELIVERED','CANCEL');
UPDATE agent_roles SET template=template||chr(10)||chr(10)||'Cancel: human-order only, overrides all process/gates/claims/pause/park, audited. Agents surface cancellation and stop, never block, never self-cancel.', updated_by='system'
WHERE template NOT LIKE '%Cancel: human-order only%';
