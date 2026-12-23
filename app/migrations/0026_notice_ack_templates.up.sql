-- 0026_notice_ack_templates — notice ack / wake-gate fix (2026-12-21).
--
-- get_notices was read-only and only spawn notices were ever consumed,
-- so review_recorded / review_requested / migration-era diff notices
-- stayed pending forever and every scheduled wake passed the wake-gate.
-- ack_notice (single + bulk by notice_type/before, spawn refused) is
-- the addressed role's ack, mirroring ack_decision; wake logic is
-- unchanged. Plane + worker templates gain the notice-discipline
-- sentence; seeds carry the same templates for fresh installs.

UPDATE agent_roles
SET template = replace(
        template,
        'Acked rows leave the pending set, so the next boot sees only what is new.',
        'Acked rows leave the pending set, so the next boot sees only what is new. Notice discipline: get_notices is pending-only and reading does not consume — ack what you acted on with ack_notice(notice_id, agent_id), bulk by notice_type/before for backlogs; you ack notices addressed to the plane; spawn notices are adapter-consumed work orders, never acked. Pending notices pass the wake-gate, so an unacked notice defeats the 0-token blocked wake.'),
    updated_by = 'system'
WHERE name = 'plane';

UPDATE agent_roles
SET template = replace(
        replace(
            template,
            'heartbeat, liveness, ack_decision.',
            'heartbeat, liveness, ack_decision, ack_notice.'),
        'Acked rows leave the pending set, so the next boot sees only what is new.',
        'Acked rows leave the pending set, so the next boot sees only what is new. Notice discipline: get_notices is pending-only and reading does not consume — ack what you acted on with ack_notice(notice_id, agent_id), bulk by notice_type/before for backlogs; you ack notices addressed to the worker; spawn notices are adapter-consumed work orders, never acked. Pending notices pass the wake-gate, so an unacked notice defeats the 0-token blocked wake.'),
    updated_by = 'system'
WHERE name = 'worker';
