-- 0026_notice_ack_templates down: remove the notice-discipline
-- sentence from the plane + worker templates.

UPDATE agent_roles
SET template = replace(
        template,
        ' Notice discipline: get_notices is pending-only and reading does not consume — ack what you acted on with ack_notice(notice_id, agent_id), bulk by notice_type/before for backlogs; you ack notices addressed to the plane; spawn notices are adapter-consumed work orders, never acked. Pending notices pass the wake-gate, so an unacked notice defeats the 0-token blocked wake.',
        ''),
    updated_by = 'system'
WHERE name = 'plane';

UPDATE agent_roles
SET template = replace(
        replace(
            template,
            'heartbeat, liveness, ack_decision, ack_notice.',
            'heartbeat, liveness, ack_decision.'),
        ' Notice discipline: get_notices is pending-only and reading does not consume — ack what you acted on with ack_notice(notice_id, agent_id), bulk by notice_type/before for backlogs; you ack notices addressed to the worker; spawn notices are adapter-consumed work orders, never acked. Pending notices pass the wake-gate, so an unacked notice defeats the 0-token blocked wake.',
        ''),
    updated_by = 'system'
WHERE name = 'worker';
