BEGIN;
CREATE TABLE case_ledger.fixture_mail_senders(
    address text NOT NULL, requester text NOT NULL, active boolean NOT NULL DEFAULT true,
    PRIMARY KEY(address, requester)
);
CREATE TABLE case_ledger.fixture_mail_recipients(
    address text PRIMARY KEY, route_ref text NOT NULL, classification text NOT NULL,
    active boolean NOT NULL DEFAULT true
);
CREATE TABLE case_ledger.fixture_mail_receipts(
    message_id text PRIMARY KEY, digest text NOT NULL, case_id uuid REFERENCES case_ledger.cases,
    state text NOT NULL CHECK (state IN ('held','accepted')), quarantine_count integer NOT NULL,
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((state='accepted') = (case_id IS NOT NULL))
);
CREATE TABLE case_ledger.fixture_mail_quarantine(
    message_id text REFERENCES case_ledger.fixture_mail_receipts, ordinal integer,
    display_name text NOT NULL, PRIMARY KEY(message_id,ordinal)
);
CREATE FUNCTION case_ledger.receive_fixture_mail(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    person text;
    route case_ledger.fixture_mail_recipients%ROWTYPE;
    prior case_ledger.fixture_mail_receipts%ROWTYPE;
    target uuid;
    result jsonb;
    held constant jsonb := '{"state":"held"}';
    total integer := jsonb_array_length(p->'attachments');
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('fixture-mail:' || (p->>'message_id'),0));
    SELECT CASE WHEN count(*)=1 THEN min(requester) END INTO person
        FROM (SELECT requester FROM case_ledger.fixture_mail_senders
              WHERE address=p->>'sender' AND active FOR SHARE) matches;
    SELECT * INTO route FROM case_ledger.fixture_mail_recipients WHERE address=p->>'recipient' AND active FOR SHARE;
    SELECT * INTO prior FROM case_ledger.fixture_mail_receipts WHERE message_id=p->>'message_id';
    IF FOUND THEN
        IF prior.state='held' OR prior.digest<>p->>'digest' OR NOT EXISTS (
            SELECT FROM case_ledger.cases WHERE id=prior.case_id AND requester_ref=person
                AND route_ref=route.route_ref AND data_classification=route.classification
        ) THEN RETURN held; END IF;
        RETURN jsonb_build_object('state','accepted','case_id',prior.case_id,'quarantined',prior.quarantine_count);
    END IF;
    IF person IS NOT NULL AND route.address IS NOT NULL THEN
        IF p ? 'in_reply_to' THEN
            SELECT c.id INTO target FROM case_ledger.fixture_mail_receipts r
            JOIN case_ledger.cases c ON c.id=r.case_id
            WHERE r.message_id=p->>'in_reply_to' AND c.requester_ref=person AND c.route_ref=route.route_ref
                AND c.data_classification=route.classification FOR SHARE OF r;
            IF target IS NOT NULL THEN
                result := case_ledger.case_conversation(jsonb_build_object('id',target,'actor',person,'role','requester',
                    'key','mail:'||(p->>'message_id'),'kind','reply','text',p->>'text','correlation',p->>'correlation'));
                IF result IS NULL THEN RAISE EXCEPTION 'Incomplete message'; END IF;
            END IF;
        ELSE
            target := case_ledger.accept_case(person,'requester',person,'help-connect','synthetic-mailbox',
                p->>'message_id',jsonb_build_object('text',p->>'text','category','general'),
                route.route_ref,route.classification,(p->>'correlation')::uuid);
        END IF;
    END IF;
    INSERT INTO case_ledger.fixture_mail_receipts(message_id,digest,case_id,state,quarantine_count)
        VALUES(p->>'message_id',p->>'digest',target,CASE WHEN target IS NULL THEN 'held' ELSE 'accepted' END,total);
    IF NOT FOUND THEN RAISE EXCEPTION 'Missing message receipt'; END IF;
    INSERT INTO case_ledger.fixture_mail_quarantine(message_id,ordinal,display_name)
        SELECT p->>'message_id',ordinality,value FROM jsonb_array_elements_text(p->'attachments') WITH ORDINALITY;
    IF (SELECT count(*) FROM case_ledger.fixture_mail_quarantine WHERE message_id=p->>'message_id') <> total THEN
        RAISE EXCEPTION 'Incomplete quarantine';
    END IF;
    IF target IS NULL THEN RETURN held; END IF;
    RETURN jsonb_build_object('state','accepted','case_id',target,'quarantined',total);
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.receive_fixture_mail(jsonb) FROM PUBLIC;
DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='helpconnect_mailbox_fixture') THEN
        CREATE ROLE helpconnect_mailbox_fixture NOLOGIN;
    END IF;
END; $$;
GRANT USAGE ON SCHEMA case_ledger TO helpconnect_mailbox_fixture;
GRANT EXECUTE ON FUNCTION case_ledger.receive_fixture_mail(jsonb) TO helpconnect_mailbox_fixture;
COMMIT;
