BEGIN;
DROP FUNCTION case_ledger.manager_report(jsonb);
DROP FUNCTION case_ledger.manager_duration(numeric[]);
DROP FUNCTION case_ledger.manager_contributions(jsonb,timestamptz,timestamptz);
DROP FUNCTION case_ledger.manager_assignment_at(timestamptz);
-- Retain administrator-supplied objectives and immutable export audit receipts.
COMMIT;
