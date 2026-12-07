BEGIN;

DROP FUNCTION case_ledger.executive_report(integer, text);
ALTER FUNCTION case_ledger.executive_report_before_023(integer, text) RENAME TO executive_report;
GRANT EXECUTE ON FUNCTION case_ledger.executive_report(integer, text) TO helpconnect_case_api;

-- The administrator-owned Survey input stays available for a lossless re-upgrade.
-- Neither the application role nor PUBLIC can read the retained table directly.
COMMIT;
