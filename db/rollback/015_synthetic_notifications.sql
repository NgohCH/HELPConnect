BEGIN;

LOCK TABLE case_ledger.notification_jobs, case_ledger.notification_fixture_receipts,
    case_ledger.notification_attempts, case_ledger.notification_recoveries,
    case_ledger.notification_escalations IN ACCESS EXCLUSIVE MODE;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM case_ledger.notification_jobs) THEN
        RAISE EXCEPTION 'Synthetic notification history must be preserved before rollback';
    END IF;
END;
$$;

DROP FUNCTION case_ledger.recover_notification(jsonb);
DROP FUNCTION case_ledger.list_notification_dead_letters(jsonb);
DROP FUNCTION case_ledger.process_notification(jsonb);
DROP TABLE case_ledger.notification_recoveries;
DROP TABLE case_ledger.notification_escalations;
DROP TABLE case_ledger.notification_attempts;
DROP TABLE case_ledger.notification_fixture_receipts;
DROP TABLE case_ledger.notification_jobs;
DROP VIEW case_ledger.notification_events;
REVOKE USAGE ON SCHEMA case_ledger FROM helpconnect_notification_worker, helpconnect_notification_admin;

COMMIT;
