BEGIN;

-- Stop the synthetic API before running this rollback.
LOCK TABLE case_ledger.cases, case_ledger.delegations, case_ledger.attachments,
    case_ledger.withdrawal_delegations, case_ledger.case_changes, case_ledger.audit IN ACCESS EXCLUSIVE MODE;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM case_ledger.case_changes)
        OR EXISTS (SELECT 1 FROM case_ledger.delegations)
        OR EXISTS (SELECT 1 FROM case_ledger.attachments)
        OR EXISTS (SELECT 1 FROM case_ledger.withdrawal_delegations)
        OR EXISTS (SELECT 1 FROM case_ledger.audit WHERE requester_ref IS NOT NULL)
        OR EXISTS (SELECT 1 FROM case_ledger.cases WHERE corrected_text IS NOT NULL)
    THEN
        RAISE EXCEPTION 'Refusing to remove populated case API schema';
    END IF;
END;
$$;

DROP FUNCTION case_ledger.read_cases(jsonb);
DROP FUNCTION case_ledger.change_case(jsonb);
DROP FUNCTION case_ledger.submit_case(jsonb);
DROP TRIGGER record_audit_requester ON case_ledger.audit;
DROP FUNCTION case_ledger.record_audit_requester();
DROP TABLE case_ledger.case_changes, case_ledger.attachments, case_ledger.withdrawal_delegations, case_ledger.delegations;
ALTER TABLE case_ledger.cases DROP COLUMN corrected_text, DROP COLUMN version;
ALTER TABLE case_ledger.audit DROP COLUMN requester_ref, DROP COLUMN previous_version, DROP COLUMN new_version;
REVOKE USAGE ON SCHEMA case_ledger FROM helpconnect_case_api;

COMMIT;
