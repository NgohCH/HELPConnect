BEGIN;

LOCK TABLE case_ledger.retired_intake_attempts IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM case_ledger.retired_intake_attempts) THEN
        RAISE EXCEPTION 'Retired intake attempts exist. Preserve the populated fixture at its matching revision.';
    END IF;
END;
$$;

DROP FUNCTION case_ledger.page_intake_queue(jsonb),
    case_ledger.submit_intake_attempt(jsonb), case_ledger.resolve_intake_attempt(jsonb),
    case_ledger.find_intake_receipt(jsonb), case_ledger.intake_attempt_lock(jsonb);
DROP TABLE case_ledger.intake_queue_views, case_ledger.retired_intake_attempts;

COMMIT;
