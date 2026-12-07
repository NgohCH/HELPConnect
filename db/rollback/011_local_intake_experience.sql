BEGIN;

LOCK TABLE case_ledger.intake_priority_reviews, case_ledger.intake_notices IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM case_ledger.intake_priority_reviews)
        OR EXISTS (SELECT 1 FROM case_ledger.intake_notices) THEN
        RAISE EXCEPTION 'Intake data exists. Preserve the populated fixture at its matching revision.';
    END IF;
END;
$$;

DROP FUNCTION case_ledger.request_intake_assistance(jsonb), case_ledger.read_intake_queue(jsonb),
    case_ledger.read_intake_case(jsonb), case_ledger.read_intake_notices(jsonb),
    case_ledger.intake_osc_cases(jsonb);
DROP VIEW case_ledger.intake_notice_archive;
DROP TABLE case_ledger.intake_priority_reviews, case_ledger.intake_notices;

COMMIT;
