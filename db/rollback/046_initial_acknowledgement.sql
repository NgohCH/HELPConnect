BEGIN;
LOCK TABLE case_ledger.audit, case_ledger.case_messages, case_ledger.receipt_template IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM case_ledger.case_messages WHERE kind = 'acknowledgement') THEN
        RAISE EXCEPTION 'Populated acknowledgement history requires a forward migration';
    END IF;
    IF EXISTS (SELECT FROM case_ledger.receipt_template WHERE body <> 'We received your request. Your reference is {reference}. {next_step}') THEN
        RAISE EXCEPTION 'Preserve configured receipt template before rollback';
    END IF;
END;
$$;
DROP TRIGGER render_initial_acknowledgement ON case_ledger.audit;
DROP FUNCTION case_ledger.record_initial_acknowledgement();
DROP INDEX case_ledger.one_initial_acknowledgement;
ALTER TABLE case_ledger.case_messages DROP CONSTRAINT case_messages_kind_check;
ALTER TABLE case_ledger.case_messages ADD CONSTRAINT case_messages_kind_check
    CHECK (kind IN ('reply','internal_note','request_information','propose_resolution','confirm','dispute'));
DROP TABLE case_ledger.receipt_template;
COMMIT;
