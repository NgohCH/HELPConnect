-- Remove the optional case-family slice only from an empty disposable fixture.
BEGIN;
LOCK TABLE case_ledger.cases, case_ledger.case_links IN SHARE ROW EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM case_ledger.case_links) THEN
        RAISE EXCEPTION 'Retain the family ledger and closure rules' USING ERRCODE = 'HC006';
    END IF;
END;
$$;
DROP TRIGGER check_family_transition ON case_ledger.cases;
DROP TRIGGER check_family_link ON case_ledger.case_links;
DROP FUNCTION case_ledger.check_family_link();
DROP FUNCTION case_ledger.check_family_transition();
DROP FUNCTION case_ledger.case_family_counts(jsonb);
DROP FUNCTION case_ledger.case_children(jsonb);
DROP TABLE case_ledger.case_links;
COMMIT;
