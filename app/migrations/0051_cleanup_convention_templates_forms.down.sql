-- 0051 down: remove neutral form versions (fails closed if tasks use them).
DELETE FROM forms WHERE (form_id='feature' AND form_version=5)
 OR (form_id IN ('bugfix','snippet-review') AND form_version=4);
