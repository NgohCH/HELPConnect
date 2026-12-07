BEGIN;
LOCK TABLE case_ledger.cases,case_ledger.case_links,case_ledger.confirmed_incident_members,
    case_ledger.incident_child_closures,case_ledger.incident_child_reopenings IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM case_ledger.confirmed_incident_members) THEN
        RAISE EXCEPTION 'Preserve confirmed incident history; disable the feature instead' USING ERRCODE='HC006';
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

DROP FUNCTION case_ledger.reopen_incident_child(jsonb),case_ledger.close_shared_incident(jsonb),
    case_ledger.incident_action(jsonb);
DROP FUNCTION case_ledger.append_incident_event(case_ledger.cases,text,text,text,jsonb,jsonb,jsonb,timestamptz,uuid,text,text);
DROP TRIGGER render_incident_notice ON case_ledger.notification_fixture_receipts;
DROP FUNCTION case_ledger.render_incident_notice();
ALTER TABLE case_ledger.notification_fixture_receipts DROP COLUMN incident_notice;
DROP TABLE case_ledger.incident_child_reopenings,case_ledger.incident_child_closures,case_ledger.confirmed_incident_members;
ALTER TABLE case_ledger.case_links DROP CONSTRAINT incident_link_pair;
COMMIT;
