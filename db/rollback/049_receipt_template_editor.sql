BEGIN;
LOCK TABLE case_ledger.receipt_template, case_ledger.service_admin_actions IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM case_ledger.receipt_template WHERE version <> 1)
       OR EXISTS (SELECT FROM case_ledger.service_admin_actions WHERE action = 'receipt-template') THEN
        RAISE EXCEPTION 'Preserve receipt template versions and edit history with a forward migration';
    END IF;
END;
$$;
DROP FUNCTION case_ledger.admin_receipt_template(jsonb);
ALTER TABLE case_ledger.receipt_template DROP COLUMN version;
COMMIT;
