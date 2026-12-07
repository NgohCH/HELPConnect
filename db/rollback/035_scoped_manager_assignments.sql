BEGIN;
-- A downgrade disables the report until a queue-scoped version is available.
-- Never restore the historical unscoped assignment projection.
DROP FUNCTION case_ledger.scoped_manager_report(jsonb);
REVOKE EXECUTE ON FUNCTION case_ledger.manager_report(jsonb) FROM helpconnect_case_api;
COMMIT;
