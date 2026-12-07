BEGIN;

-- Acquire both locks before validating existing data or replacing its rules.
LOCK TABLE case_ledger.cases, case_ledger.case_links IN SHARE ROW EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (
        SELECT FROM case_ledger.case_links l
        JOIN case_ledger.cases parent ON parent.id = l.parent_id
        JOIN case_ledger.cases child ON child.id = l.child_id
        WHERE parent.status IN ('RESOLVED','PENDING_CONFIRMATION','CLOSED_RESOLVED','CLOSED_UNRESOLVED')
          AND child.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED')
    ) THEN
        RAISE EXCEPTION 'Existing family requires authorised reconciliation' USING ERRCODE = 'HC006';
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION case_ledger.check_family_transition() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(182190, 20);
    IF (NEW.status IN ('RESOLVED','PENDING_CONFIRMATION','CLOSED_RESOLVED','CLOSED_UNRESOLVED') AND EXISTS (
        SELECT FROM case_ledger.case_links l JOIN case_ledger.cases child ON child.id = l.child_id
        WHERE l.parent_id = NEW.id AND child.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED')
    )) OR (NEW.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED') AND EXISTS (
        SELECT FROM case_ledger.case_links l JOIN case_ledger.cases parent ON parent.id = l.parent_id
        WHERE l.child_id = NEW.id AND parent.status IN ('RESOLVED','PENDING_CONFIRMATION','CLOSED_RESOLVED','CLOSED_UNRESOLVED')
    )) THEN
        RAISE EXCEPTION 'Ineligible case status' USING ERRCODE = 'HC006';
    END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION case_ledger.check_family_link() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(182190, 20);
    IF EXISTS (
        SELECT FROM case_ledger.cases parent, case_ledger.cases child
        WHERE parent.id = NEW.parent_id AND child.id = NEW.child_id
          AND parent.status IN ('RESOLVED','PENDING_CONFIRMATION','CLOSED_RESOLVED','CLOSED_UNRESOLVED')
          AND child.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED')
    ) THEN
        RAISE EXCEPTION 'Ineligible case status' USING ERRCODE = 'HC006';
    END IF;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.check_family_link() FROM PUBLIC;
CREATE TRIGGER check_family_link BEFORE INSERT ON case_ledger.case_links
FOR EACH ROW EXECUTE FUNCTION case_ledger.check_family_link();

CREATE OR REPLACE FUNCTION case_ledger.case_family_counts(p jsonb) RETURNS jsonb
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
    WITH visible AS MATERIALIZED (
        SELECT c.id FROM case_ledger.cases c
        WHERE c.osc_owner_ref = p->>'queue' AND c.data_classification = 'internal'
          AND p->>'role' IN ('agent','analyst')
    ), edges AS (
        SELECT l.parent_id, l.child_id FROM case_ledger.case_links l
        JOIN visible parent ON parent.id = l.parent_id JOIN visible child ON child.id = l.child_id
    )
    SELECT jsonb_build_object('cases', (SELECT count(*) FROM visible),
        'parent_incidents', (SELECT count(DISTINCT e.parent_id) FROM edges e WHERE NOT EXISTS
                            (SELECT FROM edges ancestor WHERE ancestor.child_id = e.parent_id)))
    WHERE p->>'role' IN ('agent','analyst');
$$;
COMMIT;
