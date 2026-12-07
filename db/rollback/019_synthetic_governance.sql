-- Stop the governance endpoint first. Preserve populated records, receipts and audit.
BEGIN;
LOCK TABLE case_ledger.synthetic_retention_records, case_ledger.synthetic_exports,
    case_ledger.synthetic_governance_audit IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM case_ledger.synthetic_retention_records)
        OR EXISTS (SELECT FROM case_ledger.synthetic_exports)
        OR EXISTS (SELECT FROM case_ledger.synthetic_governance_audit) THEN
        RAISE EXCEPTION 'Governance records present; retain schema and disable the local endpoint';
    END IF;
END;
$$;
DROP FUNCTION case_ledger.synthetic_governance(jsonb);
DROP FUNCTION IF EXISTS case_ledger.observe_synthetic_export_expiry(case_ledger.synthetic_exports,text);
DROP FUNCTION IF EXISTS case_ledger.record_synthetic_governance_event(uuid,uuid,text,text,text);
DROP TABLE case_ledger.synthetic_governance_audit, case_ledger.synthetic_exports,
    case_ledger.synthetic_retention_records;
COMMIT;
