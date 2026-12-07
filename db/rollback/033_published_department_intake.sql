BEGIN;
-- Drop only the optional acceptance adapter. Preserve case assignments, policy
-- versions, immutable workflow history and the forward-only reader.
DROP FUNCTION case_ledger.submit_published_department_case(jsonb);
COMMIT;
