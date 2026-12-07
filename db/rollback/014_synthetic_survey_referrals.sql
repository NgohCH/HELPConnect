BEGIN;

LOCK TABLE case_ledger.survey_followup_permissions, case_ledger.survey_referral_receipts
    IN ACCESS EXCLUSIVE MODE;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM case_ledger.survey_referral_receipts)
        OR EXISTS (SELECT 1 FROM case_ledger.survey_followup_permissions) THEN
        RAISE EXCEPTION 'Synthetic survey data must be preserved before rollback';
    END IF;
END;
$$;

DROP FUNCTION case_ledger.accept_survey_referral(jsonb);
DROP TABLE case_ledger.survey_referral_receipts;
DROP TABLE case_ledger.survey_followup_permissions;

COMMIT;
