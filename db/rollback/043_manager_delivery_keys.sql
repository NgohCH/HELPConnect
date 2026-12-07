BEGIN;
DROP FUNCTION case_ledger.manager_report(jsonb);
ALTER FUNCTION case_ledger.manager_report_before_043(jsonb) RENAME TO manager_report;
-- Keep the inaccurate prior reporting version inaccessible until 043 is reapplied.
REVOKE EXECUTE ON FUNCTION case_ledger.scoped_manager_report(jsonb) FROM helpconnect_case_api;
COMMIT;
