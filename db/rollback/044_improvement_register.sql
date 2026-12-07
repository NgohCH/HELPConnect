BEGIN;
DROP FUNCTION case_ledger.improvement_register(jsonb);
DROP FUNCTION case_ledger.improvement_week(jsonb);
-- Retain the operator inputs and the append-only decision/evidence history for reapplication.
COMMIT;
