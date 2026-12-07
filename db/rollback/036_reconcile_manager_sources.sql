BEGIN;

DROP FUNCTION case_ledger.manager_report(jsonb);
ALTER FUNCTION case_ledger.manager_report_before_036(jsonb) RENAME TO manager_report;
DROP FUNCTION case_ledger.manager_contributions(jsonb,timestamptz,timestamptz);
ALTER FUNCTION case_ledger.manager_contributions_before_036(jsonb,timestamptz,timestamptz)
    RENAME TO manager_contributions;
-- Preserve the case history, objectives and export receipts. Do not expose stale measurements.
REVOKE EXECUTE ON FUNCTION case_ledger.manager_report(jsonb) FROM helpconnect_case_api;
REVOKE EXECUTE ON FUNCTION case_ledger.scoped_manager_report(jsonb) FROM helpconnect_case_api;
COMMIT;
