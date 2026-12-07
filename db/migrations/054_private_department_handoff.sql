BEGIN;
DO $$ BEGIN
    EXECUTE 'CREATE VIEW case_ledger.before_private_department_handoff AS ' ||
        pg_get_viewdef('case_ledger.notification_events'::regclass);
END $$;
REVOKE ALL ON case_ledger.before_private_department_handoff FROM PUBLIC;

CREATE OR REPLACE VIEW case_ledger.notification_events AS
SELECT original.* FROM case_ledger.before_private_department_handoff original
WHERE NOT EXISTS (
    SELECT FROM case_ledger.outbox event
    JOIN case_ledger.cases c ON c.id=event.subject_ref AND c.requester_ref=original.recipient_ref
    JOIN case_ledger.local_workflow_actions action ON action.case_id=c.id
        AND action.occurred_at=event.occurred_at AND event.payload=jsonb_build_object('version',action.version)
    WHERE event.event_id=original.event_id AND event.event_type='case.workflow_updated'
      AND action.request ? 'department' AND action.request->>'action' IN ('delegate','return')
);
COMMIT;
