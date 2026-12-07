BEGIN;

LOCK TABLE case_ledger.cases, case_ledger.intake_routes, case_ledger.audit,
    case_ledger.outbox IN ACCESS EXCLUSIVE MODE;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM case_ledger.cases)
        OR EXISTS (SELECT 1 FROM case_ledger.audit)
        OR EXISTS (SELECT 1 FROM case_ledger.outbox)
        OR EXISTS (SELECT 1 FROM case_ledger.intake_routes)
    THEN
        RAISE EXCEPTION 'Case ledger contains records. Preserve the schema and data.';
    END IF;
END;
$$;

DROP FUNCTION case_ledger.accept_case(text, text, text, text, text, text, jsonb, text, text, uuid);
DROP TABLE case_ledger.outbox, case_ledger.audit, case_ledger.cases, case_ledger.intake_routes;
DROP FUNCTION case_ledger.reject_audit_change();
DROP SCHEMA case_ledger;

COMMIT;
