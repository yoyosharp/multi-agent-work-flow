-- 0039 form v2 + review-subagent + pending area + WAITING_FOR_REVIEW
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS base_commit varchar;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS head_commit varchar;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS step_id varchar;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS previous_review_id int;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS run_id varchar;
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS parent_plane varchar;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS step_id varchar;
CREATE TABLE IF NOT EXISTS pending_items (
  pending_id serial PRIMARY KEY, project_id varchar, source varchar NOT NULL,
  author varchar, body text NOT NULL, state varchar NOT NULL DEFAULT 'pending',
  duplicate_of int, promoted_task_id varchar,
  created_at bigint, created_by varchar, updated_at bigint, updated_by varchar);
-- transition rows WAITING_FOR_REVIEW
INSERT INTO transitions (form_id, form_version, from_status, to_status, gate, created_at, created_by, updated_at, updated_by)
SELECT NULL,NULL,a,b,'form-v2',extract(epoch FROM now())::bigint,'system',extract(epoch FROM now())::bigint,'system'
FROM (VALUES ('IN_PROGRESS','WAITING_FOR_REVIEW'),('WAITING_FOR_REVIEW','IN_PROGRESS'),('WAITING_FOR_REVIEW','IN_REVIEW'),('WAITING_FOR_REVIEW','DONE'),('WAITING_FOR_REVIEW','CANCEL'),('WAITING_FOR_REVIEW','ON_STALE'),('ON_STALE','WAITING_FOR_REVIEW'),('IN_REVIEW','IN_PROGRESS'),('IN_REVIEW','WAITING_FOR_REVIEW'),('PLANNED','WAITING_FOR_REVIEW'),('DONE','WAITING_FOR_REVIEW'),('IN_PROGRESS','DONE'),('WAITING_FOR_REVIEW','PLANNED')) v(a,b)
WHERE NOT EXISTS (SELECT 1 FROM transitions t WHERE t.form_id IS NULL AND t.from_status=v.a AND t.to_status=v.b);
-- reviewer role removed (history preserved in reviews/decisions strings)
DELETE FROM agent_roles WHERE name='reviewer';
UPDATE agents SET role='plane' WHERE role='reviewer';
-- pending review slots -> review-subagent assignments (notice to plane)
INSERT INTO notices (task_id, recipient_role, notice_type, body, created_at, created_by, updated_at, updated_by)
SELECT r.task_id,'plane','review_subagent_assignment',
 '{"task_id":"'||r.task_id||'","phase":"'||COALESCE(r.phase,'')||'","review_id":'||r.review_id||',"actor":"review-subagent","migrated":true}',
 extract(epoch FROM now())::bigint,'system',extract(epoch FROM now())::bigint,'system'
FROM reviews r JOIN tasks t ON t.task_id=r.task_id
WHERE r.verdict IS NULL AND t.status NOT IN ('DELIVERED','CANCEL')
AND NOT EXISTS (SELECT 1 FROM notices n WHERE n.task_id=r.task_id AND n.notice_type='review_subagent_assignment' AND n.body LIKE '%"review_id":'||r.review_id||'%');
-- not-delivered feature v0/v1 -> v2 phase remap (delivered/cancel frozen)
UPDATE tasks SET phase=CASE phase WHEN 'section-3-1' THEN 'code-review' WHEN 'manual-test' THEN 'smoke-test' ELSE phase END,
 step_id='feature-v2-'||CASE phase WHEN 'intake' THEN '01-intake' WHEN 'charter' THEN '02-charter' WHEN 'plan' THEN '03-plan' WHEN 'plan-review' THEN '04-plan-review' WHEN 'human-approval' THEN '05-human-approval' WHEN 'impl' THEN '06-impl' WHEN 'section-3-1' THEN '07-code-review' WHEN 'fix' THEN '08-fix' WHEN 'unit-test' THEN '09-unit-test' WHEN 'smoke-test' THEN '11-smoke-test' WHEN 'manual-test' THEN '11-smoke-test' WHEN 'final-review' THEN '13-final-review' WHEN 'done' THEN '15-done' WHEN 'delivery-approval' THEN '16-delivery-approval'
   WHEN 'test-result-review' THEN CASE WHEN EXISTS (SELECT 1 FROM artifacts a WHERE a.task_id=tasks.task_id AND a.name LIKE 'manual-test%') THEN '12-test-result-review' ELSE '10-test-result-review' END
   ELSE phase END,
 status=CASE WHEN status='IN_REVIEW' THEN 'WAITING_FOR_REVIEW' ELSE status END,
 form_version=2, updated_by='system'
WHERE form_id='feature' AND form_version IN (0,1) AND status NOT IN ('DELIVERED','CANCEL');
INSERT INTO audit_trail (entity, entity_id, action, actor)
SELECT 'task', task_id, 'migration:form-v2', 'system' FROM tasks WHERE form_id='feature' AND form_version=2 AND status NOT IN ('DELIVERED','CANCEL');
