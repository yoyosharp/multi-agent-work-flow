-- 0006_status_cancel down: restore CANCELLED (the pre-rename spelling).

UPDATE transitions SET to_status = 'CANCELLED' WHERE to_status = 'CANCEL';
UPDATE transitions SET from_status = 'CANCELLED' WHERE from_status = 'CANCEL';
UPDATE tasks SET status = 'CANCELLED' WHERE status = 'CANCEL';
