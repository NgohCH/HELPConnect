BEGIN;

CREATE TABLE case_ledger.case_messages (
    sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    case_id uuid NOT NULL REFERENCES case_ledger.cases,
    actor_ref text NOT NULL,
    author_role text NOT NULL,
    command_key text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('reply','internal_note','request_information','propose_resolution','confirm','dispute')),
    body text NOT NULL CHECK (octet_length(body) BETWEEN 1 AND 4000),
    proposal uuid REFERENCES case_ledger.case_messages(message_id),
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(case_id,actor_ref,command_key)
);
CREATE INDEX case_message_timeline ON case_ledger.case_messages(case_id,sequence);
CREATE UNIQUE INDEX one_response_to_proposal ON case_ledger.case_messages(proposal) WHERE proposal IS NOT NULL;
CREATE TRIGGER immutable_case_messages BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.case_messages
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE FUNCTION case_ledger.case_conversation(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    target case_ledger.cases%ROWTYPE;
    saved case_ledger.case_messages%ROWTYPE;
    proposal_id uuid := (p->>'proposal')::uuid;
    message_kind text := p->>'kind';
    is_student boolean := p->>'role' = 'requester';
BEGIN
    SELECT * INTO target FROM case_ledger.cases c WHERE c.id=(p->>'id')::uuid AND (
        (is_student AND c.requester_ref = p->>'actor') OR EXISTS (
            SELECT FROM case_ledger.intake_osc_cases(p) permitted WHERE permitted.id=c.id
        )
    ) FOR UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF case_ledger.read_intake_case(p) IS NULL THEN RETURN NULL; END IF;
    IF message_kind IS NULL THEN
        RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object(
            'id',message_id, 'kind',kind, 'text',body, 'at',recorded_at,
            'author',CASE WHEN author_role='requester' THEN 'Student' ELSE 'OSC' END,
            'proposal',proposal) ORDER BY sequence),'[]'::jsonb)
            FROM case_ledger.case_messages WHERE case_id=target.id AND (NOT is_student OR kind <> 'internal_note'));
    END IF;
    IF (is_student AND message_kind NOT IN ('reply','confirm','dispute')) OR
       (NOT is_student AND message_kind IN ('confirm','dispute')) THEN RETURN NULL; END IF;
    SELECT * INTO saved FROM case_ledger.case_messages WHERE case_id=target.id
        AND actor_ref=p->>'actor' AND command_key=p->>'key';
    IF FOUND THEN
        IF (saved.kind,saved.body,saved.proposal) IS DISTINCT FROM (message_kind,p->>'text',proposal_id) THEN
            RAISE EXCEPTION 'Conflicting request' USING ERRCODE='HC001';
        END IF;
        RETURN jsonb_build_object('id',saved.message_id);
    END IF;
    IF message_kind IN ('confirm','dispute') THEN
        IF proposal_id IS NULL OR proposal_id IS DISTINCT FROM (
            SELECT message_id FROM case_ledger.case_messages
            WHERE case_id=target.id AND kind='propose_resolution' ORDER BY sequence DESC LIMIT 1
        ) OR EXISTS (SELECT FROM case_ledger.case_messages WHERE proposal=proposal_id) THEN
            RAISE EXCEPTION 'Ineligible case status' USING ERRCODE='HC006';
        END IF;
    ELSIF proposal_id IS NOT NULL THEN
        RAISE EXCEPTION 'Unexpected proposal' USING ERRCODE='22023';
    END IF;
    INSERT INTO case_ledger.case_messages(case_id,actor_ref,author_role,command_key,kind,body,proposal)
    VALUES(target.id,p->>'actor',p->>'role',p->>'key',message_kind,p->>'text',proposal_id)
    RETURNING * INTO STRICT saved;
    INSERT INTO case_ledger.audit(case_id,actor_ref,acting_role,source_system,correlation_id,previous_status,
        new_status,policy_version,reason,occurred_at)
    VALUES(target.id,p->>'actor',p->>'role',target.source_system,(p->>'correlation')::uuid,target.status,
        target.status,'local-conversation-v1',message_kind,saved.recorded_at);
    IF NOT FOUND THEN RAISE EXCEPTION 'Missing message audit'; END IF;
    IF message_kind <> 'internal_note' THEN
        INSERT INTO case_ledger.outbox(subject_ref,event_type,schema_version,source_system,correlation_id,
            data_classification,payload,occurred_at)
        VALUES(target.id,'case.conversation','1.0',target.source_system,(p->>'correlation')::uuid,
            target.data_classification,jsonb_build_object('message_id',saved.message_id),saved.recorded_at);
        IF NOT FOUND THEN RAISE EXCEPTION 'Missing conversation event'; END IF;
    END IF;
    RETURN jsonb_build_object('id',saved.message_id);
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.case_conversation(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.case_conversation(jsonb) TO helpconnect_case_api;
COMMIT;
