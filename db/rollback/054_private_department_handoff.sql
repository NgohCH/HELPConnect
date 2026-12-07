BEGIN;
LOCK TABLE case_ledger.local_workflow_actions, case_ledger.outbox IN SHARE MODE;
DO $$ BEGIN
    IF EXISTS (
        SELECT FROM case_ledger.local_workflow_actions action
        JOIN case_ledger.outbox event ON event.subject_ref=action.case_id
            AND event.occurred_at=action.occurred_at AND event.payload=jsonb_build_object('version',action.version)
        JOIN case_ledger.audit a ON a.case_id=action.case_id AND a.correlation_id=event.correlation_id
            AND a.new_version=action.version
        WHERE action.request ? 'department' AND action.request->>'action' IN ('delegate','return')
          AND event.event_type='case.workflow_updated'
          AND a.new_status IN ('ASSIGNED','WAITING_USER','WAITING_VENDOR','WAITING_DEPARTMENT')
    ) THEN
        RAISE EXCEPTION 'Rollback would expose an internal department handoff to a requester';
    END IF;
    EXECUTE 'CREATE OR REPLACE VIEW case_ledger.notification_events AS ' ||
        pg_get_viewdef('case_ledger.before_private_department_handoff'::regclass);
END $$;
DROP VIEW case_ledger.before_private_department_handoff;
COMMIT;
