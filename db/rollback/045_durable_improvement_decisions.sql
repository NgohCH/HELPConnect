BEGIN;
-- Preserve evidence membership and receipts; disable the reviewed path until 045 is reapplied.
REVOKE EXECUTE ON FUNCTION case_ledger.improvement_register(jsonb) FROM helpconnect_case_api;
COMMIT;
