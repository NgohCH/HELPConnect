BEGIN;
CREATE OR REPLACE VIEW case_ledger.notification_events AS
SELECT e.event_id, c.id AS case_id, c.requester_ref AS recipient_ref, e.occurred_at, 'acceptance'::text AS delivery_key
FROM case_ledger.outbox e
JOIN case_ledger.cases c ON c.id = e.subject_ref
WHERE e.event_type = 'case.accepted' AND e.schema_version = '1.0'
    AND e.source_system = 'help-connect' AND c.source_system = e.source_system
    AND e.data_classification = c.data_classification AND e.payload = '{}'::jsonb
    AND c.requester_ref IN ('synthetic-person-a', 'synthetic-person-b')
    AND EXISTS (
        SELECT 1 FROM case_ledger.audit a
        WHERE a.case_id = c.id AND a.correlation_id = e.correlation_id
            AND a.source_system = e.source_system AND a.occurred_at = e.occurred_at
            AND a.reason = 'case accepted' AND a.new_status = 'NEW'
            AND a.actor_ref = c.accepted_by AND a.requester_ref = c.requester_ref
    )
UNION ALL
SELECT e.event_id, c.id, c.requester_ref, e.occurred_at, 'update:' || e.correlation_id
FROM case_ledger.outbox e JOIN case_ledger.cases c ON c.id=e.subject_ref
JOIN case_ledger.audit a ON a.case_id=c.id AND a.correlation_id=e.correlation_id
    AND a.requester_ref=c.requester_ref AND a.source_system=e.source_system AND a.occurred_at=e.occurred_at
LEFT JOIN case_ledger.case_messages m ON m.case_id=c.id AND m.message_id::text=e.payload->>'message_id'
JOIN case_ledger.service_notification_rules r ON r.enabled AND r.kind=CASE
    WHEN e.event_type='case.conversation' AND m.author_role IN ('agent','restricted-agent')
         AND a.reason=m.kind AND m.recorded_at=e.occurred_at THEN m.kind
    WHEN e.event_type='case.workflow_updated' AND a.new_version::text=e.payload->>'version' THEN
        CASE WHEN a.new_status IN ('WAITING_USER','WAITING_VENDOR') THEN 'wait'
             WHEN a.new_status IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED') THEN 'closure'
             WHEN a.new_status='ASSIGNED' THEN 'assignment' END
    WHEN e.event_type='case.withdrawn' AND a.new_status='WITHDRAWN' THEN 'closure' END
WHERE e.source_system='help-connect' AND c.source_system=e.source_system AND e.schema_version='1.0'
    AND e.data_classification=c.data_classification AND c.requester_ref IN ('synthetic-person-a','synthetic-person-b')
UNION ALL
SELECT e.event_id,c.id,
    CASE c.data_classification WHEN 'internal' THEN 'synthetic-osc-agent' ELSE 'synthetic-restricted-osc-agent' END,
    e.occurred_at,'alert:' || s.alert_id || ':' || s.kind
FROM case_ledger.service_alert_steps s JOIN case_ledger.service_alerts t ON t.id=s.alert_id
JOIN case_ledger.outbox e ON e.event_id=s.event_id JOIN case_ledger.cases c ON c.id=t.case_id
JOIN case_ledger.service_notification_rules r ON r.kind=s.kind AND r.enabled
WHERE e.subject_ref=c.id AND e.source_system='help-connect' AND c.source_system=e.source_system
    AND e.event_type='case.service_alert' AND e.schema_version='1.0'
    AND c.osc_owner_ref=t.owner_ref AND c.data_classification=t.classification
    AND e.data_classification=c.data_classification AND c.osc_owner_ref =
        CASE c.data_classification WHEN 'internal' THEN 'synthetic-osc-queue' ELSE 'synthetic-restricted-osc' END
UNION ALL
SELECT e.event_id, c.id, h.assignee_ref, e.occurred_at, 'assignment:' || h.correlation_id
FROM case_ledger.case_assignments h
JOIN case_ledger.cases c ON c.id=h.case_id AND c.osc_owner_ref=h.queue_ref
JOIN case_ledger.osc_queue_agents roster ON roster.queue_ref=h.queue_ref AND roster.agent_ref=h.assignee_ref
JOIN case_ledger.outbox e ON e.subject_ref=c.id AND e.correlation_id=h.correlation_id
JOIN case_ledger.service_notification_rules r ON r.kind='assignment' AND r.enabled
WHERE e.source_system='help-connect' AND c.source_system=e.source_system
  AND e.event_type='case.assignment_changed' AND e.schema_version='1.0' AND e.payload='{}'::jsonb
  AND e.data_classification=c.data_classification AND e.occurred_at=h.recorded_at
  AND h.queue_ref=CASE c.data_classification WHEN 'internal' THEN 'synthetic-osc-queue'
                                            WHEN 'restricted' THEN 'synthetic-restricted-osc' END
  AND NOT EXISTS (SELECT FROM case_ledger.case_assignments newer
                  WHERE newer.case_id=c.id AND newer.sequence>h.sequence)
  AND EXISTS (SELECT FROM case_ledger.audit a WHERE a.case_id=c.id AND a.correlation_id=h.correlation_id
              AND a.source_system=e.source_system AND a.occurred_at=h.recorded_at
              AND a.reason='case assignment changed' AND a.actor_ref=h.actor_ref);
COMMIT;
