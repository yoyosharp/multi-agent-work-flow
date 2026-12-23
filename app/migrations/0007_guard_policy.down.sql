-- 0007_guard_policy down: remove the seeded guard-policy row.

DELETE FROM guard_policy WHERE name = 'domain-guard-v1';
