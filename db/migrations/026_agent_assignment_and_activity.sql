BEGIN;

CREATE TABLE case_ledger.osc_queue_agents (
    queue_ref text NOT NULL, agent_ref text NOT NULL, display_name text NOT NULL,
    PRIMARY KEY (queue_ref, agent_ref)
);
INSERT INTO case_ledger.osc_queue_agents VALUES
    ('synthetic-osc-queue','synthetic-osc-agent','Test OSC agent'),
    ('synthetic-osc-queue','synthetic-osc-agent-2','Test OSC colleague'),
    ('synthetic-restricted-osc','synthetic-restricted-osc-agent','Test restricted OSC agent');

CREATE TABLE case_ledger.case_assignments (
    sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    case_id uuid NOT NULL REFERENCES case_ledger.cases,
    queue_ref text NOT NULL, actor_ref text NOT NULL, assignee_ref text, command_key text NOT NULL,
    expected_sequence bigint NOT NULL, context text NOT NULL CHECK (octet_length(context) BETWEEN 1 AND 1000),
    due_at timestamptz, correlation_id uuid NOT NULL UNIQUE, recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(case_id,actor_ref,command_key)
);
CREATE INDEX assignment_history ON case_ledger.case_assignments(case_id,sequence);
CREATE TRIGGER immutable_case_assignments BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.case_assignments
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE FUNCTION case_ledger.agent_assignment(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    target case_ledger.cases%ROWTYPE;
    current_assignment case_ledger.case_assignments%ROWTYPE;
    saved case_ledger.case_assignments%ROWTYPE;
    expected bigint := (p->>'expected_sequence')::bigint;
    roster jsonb;
BEGIN
    IF NOT EXISTS (SELECT FROM case_ledger.osc_queue_agents WHERE queue_ref=p->>'queue' AND agent_ref=p->>'actor') THEN RETURN NULL; END IF;
    SELECT * INTO target FROM case_ledger.cases c WHERE c.id=(p->>'id')::uuid
        AND EXISTS (SELECT FROM case_ledger.intake_osc_cases(p) permitted WHERE permitted.id=c.id)
        FOR UPDATE;
    IF NOT FOUND OR NOT EXISTS (SELECT FROM case_ledger.intake_osc_cases(p) WHERE id=target.id) THEN RETURN NULL; END IF;
    IF target.data_classification='restricted' THEN
        INSERT INTO case_ledger.audit(case_id,actor_ref,acting_role,source_system,correlation_id,
            previous_status,new_status,policy_version,reason,occurred_at)
        VALUES(target.id,p->>'actor',p->>'role',target.source_system,(p->>'correlation')::uuid,
            target.status,target.status,'local-agent-v1','restricted assignment read',statement_timestamp());
        IF NOT FOUND THEN RAISE EXCEPTION 'Incomplete assignment access audit'; END IF;
    END IF;
    SELECT * INTO current_assignment FROM case_ledger.case_assignments WHERE case_id=target.id AND queue_ref=p->>'queue' ORDER BY sequence DESC LIMIT 1;
    IF p->>'key' IS NULL THEN
        SELECT jsonb_object_agg(agent_ref,display_name) INTO roster FROM case_ledger.osc_queue_agents WHERE queue_ref=p->>'queue';
        RETURN jsonb_build_object('sequence',coalesce(current_assignment.sequence,0)::text,
            'assignee',current_assignment.assignee_ref,'context',current_assignment.context,'due_at',current_assignment.due_at,'agents',roster);
    END IF;
    SELECT * INTO saved FROM case_ledger.case_assignments
        WHERE case_id=target.id AND queue_ref=p->>'queue' AND actor_ref=p->>'actor' AND command_key=p->>'key';
    IF FOUND THEN
        IF (saved.assignee_ref,saved.context,saved.expected_sequence,saved.due_at)
            IS DISTINCT FROM (p->>'assignee',p->>'context',expected,(p->>'due_at')::timestamptz) THEN
            RAISE EXCEPTION 'Conflicting handoff retry' USING ERRCODE='HC001';
        END IF;
    ELSE
        IF p->>'assignee' IS NOT NULL AND NOT EXISTS (SELECT FROM case_ledger.osc_queue_agents
            WHERE queue_ref=p->>'queue' AND agent_ref=p->>'assignee') THEN
            RAISE EXCEPTION 'Recipient outside queue' USING ERRCODE='HC003';
        END IF;
        IF expected IS DISTINCT FROM coalesce(current_assignment.sequence,0)
            OR current_assignment.assignee_ref IS NOT DISTINCT FROM p->>'assignee' THEN
            RAISE EXCEPTION 'Assignment changed' USING ERRCODE='HC005';
        END IF;
        INSERT INTO case_ledger.case_assignments(case_id, queue_ref, actor_ref, assignee_ref, command_key,
            expected_sequence, context, due_at, correlation_id)
        VALUES(target.id,p->>'queue',p->>'actor',p->>'assignee',p->>'key',expected,p->>'context',(p->>'due_at')::timestamptz,(p->>'correlation')::uuid)
        RETURNING * INTO STRICT saved;
        INSERT INTO case_ledger.audit(case_id,actor_ref,acting_role,source_system,correlation_id,
            previous_status,new_status,policy_version,reason,occurred_at)
        VALUES(target.id,p->>'actor',p->>'role',target.source_system,saved.correlation_id,
            target.status,target.status,'local-agent-v1','case assignment changed',saved.recorded_at);
        INSERT INTO case_ledger.outbox(subject_ref,event_type,schema_version,source_system,correlation_id,
            data_classification,payload,occurred_at)
        VALUES(target.id,'case.assignment_changed','1.0',target.source_system,saved.correlation_id,
            target.data_classification,'{}',saved.recorded_at);
    END IF;
    IF NOT EXISTS (SELECT FROM case_ledger.audit a JOIN case_ledger.outbox e
            ON e.subject_ref=a.case_id AND e.correlation_id=a.correlation_id
            WHERE a.case_id=target.id AND a.correlation_id=saved.correlation_id AND a.actor_ref=saved.actor_ref
            AND a.reason='case assignment changed' AND e.event_type='case.assignment_changed'
            AND a.occurred_at=saved.recorded_at AND e.occurred_at=saved.recorded_at) THEN
        RAISE EXCEPTION 'Incomplete assignment receipt';
    END IF;
    RETURN jsonb_build_object('sequence',saved.sequence::text);
END;
$$;

CREATE FUNCTION case_ledger.agent_queue_page(p jsonb) RETURNS jsonb
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    WITH page AS MATERIALIZED (SELECT case_ledger.page_intake_queue(p) AS response)
    SELECT CASE WHEN response IS NOT NULL THEN response || jsonb_build_object('cases',(
        SELECT coalesce(jsonb_agg(item || jsonb_build_object('assigned_to',agent.display_name,'due_at',latest.due_at) ORDER BY position),'[]')
        FROM jsonb_array_elements(response->'cases') WITH ORDINALITY AS shown(item,position)
        LEFT JOIN LATERAL (SELECT assignee_ref,due_at FROM case_ledger.case_assignments
            WHERE case_id=(item->>'id')::uuid AND queue_ref=p->>'queue' ORDER BY sequence DESC LIMIT 1) latest ON true
        LEFT JOIN case_ledger.osc_queue_agents agent ON agent.queue_ref=p->>'queue' AND agent.agent_ref=latest.assignee_ref
    )) END FROM page;
$$;

CREATE FUNCTION case_ledger.agent_activity(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    first_at timestamptz := (p->>'from')::date::timestamp AT TIME ZONE 'Asia/Kuala_Lumpur';
    end_at timestamptz := ((p->>'through')::date + 1)::timestamp AT TIME ZONE 'Asia/Kuala_Lumpur';
    result jsonb;
    confirmed boolean;
BEGIN
    IF NOT EXISTS (SELECT FROM case_ledger.osc_queue_agents WHERE queue_ref=p->>'queue' AND agent_ref=p->>'actor') THEN RETURN NULL; END IF;
    WITH scoped AS MATERIALIZED (SELECT id,status,source_system FROM case_ledger.intake_osc_cases(p)),
    first_responses AS (
        SELECT DISTINCT ON(m.case_id) m.case_id,m.actor_ref,m.recorded_at
        FROM case_ledger.case_messages m JOIN scoped ON scoped.id=m.case_id
        WHERE m.author_role IN ('agent','restricted-agent') AND m.kind IN ('reply','request_information','propose_resolution')
        ORDER BY m.case_id,m.sequence
    ), events AS MATERIALIZED (
        SELECT h.case_id,h.recorded_at,'assignment' AS kind
        FROM case_ledger.case_assignments h JOIN scoped ON scoped.id=h.case_id WHERE h.assignee_ref=p->>'actor' AND h.queue_ref=p->>'queue'
        UNION ALL SELECT case_id,recorded_at,'response' FROM first_responses WHERE actor_ref=p->>'actor'
        UNION ALL SELECT a.case_id,a.occurred_at,'resolution' FROM case_ledger.audit a
            JOIN scoped ON scoped.id=a.case_id WHERE a.actor_ref=p->>'actor' AND a.acting_role IN ('agent','restricted-agent')
            AND a.previous_status IS NOT NULL AND a.previous_status <> 'RESOLVED' AND a.new_status='RESOLVED'
    ), period AS MATERIALIZED (SELECT * FROM events WHERE recorded_at>=first_at AND recorded_at<end_at),
    audited AS (
        INSERT INTO case_ledger.audit(case_id,actor_ref,acting_role,source_system,correlation_id,
            previous_status,new_status,policy_version,reason,occurred_at)
        SELECT id,p->>'actor',p->>'role',source_system,(p->>'correlation')::uuid,status,status,
            'local-agent-v1','restricted personal statistics read',statement_timestamp()
        FROM scoped WHERE p->>'role'='restricted-agent' AND id IN (SELECT case_id FROM period)
        RETURNING case_id
    )
    SELECT jsonb_build_object('assignments',count(*) FILTER (WHERE kind='assignment'),
        'first_responses',count(*) FILTER (WHERE kind='response'),'resolutions',count(*) FILTER (WHERE kind='resolution')),
        p->>'role' <> 'restricted-agent' OR NOT EXISTS (
            SELECT case_id FROM period EXCEPT SELECT case_id FROM audited
        ) INTO result, confirmed FROM period;
    IF confirmed IS DISTINCT FROM true THEN RAISE EXCEPTION 'Incomplete restricted statistics audit'; END IF;
    RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.agent_assignment(jsonb),case_ledger.agent_activity(jsonb),case_ledger.agent_queue_page(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.agent_assignment(jsonb),case_ledger.agent_activity(jsonb),case_ledger.agent_queue_page(jsonb) TO helpconnect_case_api;
COMMIT;
