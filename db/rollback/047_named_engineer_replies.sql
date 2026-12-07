BEGIN;
LOCK TABLE case_ledger.pilot_it_staff, case_ledger.pilot_it_assignments, case_ledger.pilot_it_replies
    IN ACCESS EXCLUSIVE MODE;
DO $$ BEGIN
    IF EXISTS (SELECT FROM case_ledger.pilot_it_assignments) OR EXISTS (SELECT FROM case_ledger.pilot_it_staff) THEN
        RAISE EXCEPTION 'Populated IT fixture requires the matching snapshot or a forward migration';
    END IF;
    EXECUTE 'CREATE OR REPLACE VIEW case_ledger.notification_events AS ' ||
        pg_get_viewdef('case_ledger.before_named_it_notification_events'::regclass);
END $$;
DROP VIEW case_ledger.before_named_it_notification_events;
DROP FUNCTION case_ledger.case_conversation(jsonb);
ALTER FUNCTION case_ledger.before_named_it_conversation(jsonb) RENAME TO case_conversation;
GRANT EXECUTE ON FUNCTION case_ledger.case_conversation(jsonb) TO helpconnect_case_api;
DROP FUNCTION case_ledger.pilot_engineer_work(jsonb);
DROP VIEW case_ledger.active_pilot_it_work;
DROP TRIGGER end_pilot_it_assignments ON case_ledger.cases;
DROP FUNCTION case_ledger.end_pilot_it_assignments();
DROP TABLE case_ledger.pilot_it_replies;
DROP TABLE case_ledger.pilot_it_assignments;
DROP FUNCTION case_ledger.lock_pilot_assignment_case();
DROP TABLE case_ledger.pilot_it_staff;
COMMIT;
