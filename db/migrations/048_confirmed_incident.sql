BEGIN;
-- Only the local fixture owner records confirmation. The API role has no write grant.
ALTER TABLE case_ledger.case_links ADD CONSTRAINT incident_link_pair UNIQUE(parent_id,child_id);
CREATE TABLE case_ledger.confirmed_incident_members (
    parent_id uuid NOT NULL,
    child_id uuid PRIMARY KEY,
    FOREIGN KEY(parent_id,child_id) REFERENCES case_ledger.case_links(parent_id,child_id)
);
CREATE TRIGGER confirmed_members_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
ON case_ledger.confirmed_incident_members FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE TABLE case_ledger.incident_child_closures (
    child_id uuid PRIMARY KEY REFERENCES case_ledger.confirmed_incident_members(child_id),
    version bigint NOT NULL,
    FOREIGN KEY(child_id,version) REFERENCES case_ledger.local_workflow_actions(case_id,version)
);
CREATE TRIGGER incident_closures_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
ON case_ledger.incident_child_closures FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();
CREATE TABLE case_ledger.incident_child_reopenings (
    child_id uuid PRIMARY KEY REFERENCES case_ledger.incident_child_closures(child_id),
    version bigint NOT NULL,
    FOREIGN KEY(child_id,version) REFERENCES case_ledger.local_workflow_actions(case_id,version)
    DEFERRABLE INITIALLY DEFERRED
);
CREATE TRIGGER incident_reopenings_append_only BEFORE UPDATE OR DELETE OR TRUNCATE
ON case_ledger.incident_child_reopenings FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

-- Retain the ordinary family guard. An individually reopened incident member may
-- continue progressing under a closed parent after its audited requester command.
CREATE OR REPLACE FUNCTION case_ledger.check_family_transition() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    PERFORM pg_advisory_xact_lock(182190,20);
    IF (NEW.status IN ('RESOLVED','PENDING_CONFIRMATION','CLOSED_RESOLVED','CLOSED_UNRESOLVED') AND EXISTS (
        SELECT FROM case_ledger.case_links l JOIN case_ledger.cases c ON c.id=l.child_id
        WHERE l.parent_id=NEW.id AND c.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED')
    )) OR (NEW.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED') AND EXISTS (
        SELECT FROM case_ledger.case_links l JOIN case_ledger.cases parent ON parent.id=l.parent_id
        WHERE l.child_id=NEW.id AND parent.status IN ('RESOLVED','PENDING_CONFIRMATION','CLOSED_RESOLVED','CLOSED_UNRESOLVED')
          AND NOT (parent.status='CLOSED_RESOLVED' AND EXISTS (
              SELECT FROM case_ledger.incident_child_reopenings r WHERE r.child_id=NEW.id
          ))
    )) THEN
        RAISE EXCEPTION 'Ineligible case status' USING ERRCODE='HC006';
    END IF;
    RETURN NEW;
END;
$$;

ALTER TABLE case_ledger.notification_fixture_receipts ADD COLUMN incident_notice jsonb;
CREATE FUNCTION case_ledger.render_incident_notice() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    SELECT o.payload->'notice' INTO NEW.incident_notice
    FROM case_ledger.outbox o JOIN case_ledger.incident_child_closures x ON x.child_id=o.subject_ref
    JOIN case_ledger.cases c ON c.id=x.child_id
    WHERE o.event_id=NEW.event_id AND c.id=NEW.case_id AND c.requester_ref=NEW.recipient_ref
      AND o.event_type='case.workflow_updated' AND o.payload->>'version'=x.version::text
      AND o.payload#>>'{notice,case}'=c.id::text AND o.payload#>>'{notice,path}'='/intake';
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.render_incident_notice() FROM PUBLIC;
CREATE TRIGGER render_incident_notice BEFORE INSERT ON case_ledger.notification_fixture_receipts
FOR EACH ROW EXECUTE FUNCTION case_ledger.render_incident_notice();

CREATE FUNCTION case_ledger.incident_action(p jsonb) RETURNS text
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT CASE
      WHEN p->>'role'='agent' AND p->>'actor'='synthetic-osc-agent'
        AND EXISTS (SELECT FROM case_ledger.confirmed_incident_members m WHERE m.parent_id=c.id)
      THEN 'close'
      WHEN p->>'role'='requester' AND c.requester_ref=p->>'actor' AND c.status='CLOSED_RESOLVED'
        AND EXISTS (SELECT FROM case_ledger.incident_child_closures x WHERE x.child_id=c.id)
        AND NOT EXISTS (SELECT FROM case_ledger.incident_child_reopenings r WHERE r.child_id=c.id)
      THEN 'reopen' END
    FROM case_ledger.cases c WHERE c.id=(p->>'id')::uuid AND c.data_classification='internal'
      AND c.osc_owner_ref='synthetic-osc-queue' AND c.source_system='help-connect';
$$;

-- Private append primitive shared only by the two scoped commands below.
CREATE FUNCTION case_ledger.append_incident_event(c case_ledger.cases, actor text, acting_role text,
    retry_key text, command jsonb, outcome jsonb, receipt jsonb, event_time timestamptz,
    correlation uuid, next_status text, explanation text) RETURNS void
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
DECLARE event_id uuid;
BEGIN
    UPDATE case_ledger.cases SET status=next_status,version=version+1 WHERE id=c.id AND version=c.version;
    IF NOT FOUND THEN RAISE EXCEPTION 'Case version changed' USING ERRCODE='HC005'; END IF;
    INSERT INTO case_ledger.local_workflow_actions(case_id,version,actor_ref,idempotency_key,request,outcome,response,occurred_at)
    VALUES(c.id,c.version+1,actor,retry_key,command,outcome,receipt,event_time);
    IF NOT FOUND THEN RAISE EXCEPTION 'Missing incident workflow event'; END IF;
    INSERT INTO case_ledger.audit(case_id,actor_ref,acting_role,source_system,correlation_id,previous_status,
        new_status,policy_version,reason,occurred_at,previous_version)
    VALUES(c.id,actor,acting_role,c.source_system,correlation,c.status,next_status,
        'CASE-02-shared-incident-v1',explanation,event_time,c.version);
    IF NOT FOUND THEN RAISE EXCEPTION 'Missing incident audit'; END IF;
    INSERT INTO case_ledger.outbox(subject_ref,event_type,schema_version,source_system,correlation_id,
        data_classification,payload,occurred_at)
    VALUES(c.id,'case.workflow_updated','1.0',c.source_system,correlation,c.data_classification,
        jsonb_build_object('version',c.version+1) ||
        CASE WHEN outcome->>'incident'='child_close' THEN jsonb_build_object(
            'notice',jsonb_build_object('path','/intake','case',c.id,'text',
                'Open your case and choose Reopen my case if the fix did not resolve your issue.')) ELSE '{}'::jsonb END,event_time)
    RETURNING case_ledger.outbox.event_id INTO STRICT event_id;
END;
$$;

CREATE FUNCTION case_ledger.close_shared_incident(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    parent case_ledger.cases; child case_ledger.cases; prior case_ledger.local_workflow_actions;
    command jsonb:=p->'request'; receipt jsonb:=p->'response';
    at_time timestamptz:=(p->>'as_of')::timestamptz; correlation uuid:=(p->>'correlation')::uuid;
BEGIN
    PERFORM pg_advisory_xact_lock(182190,20);
    IF p->>'role' IS DISTINCT FROM 'agent' OR p->>'actor' IS DISTINCT FROM 'synthetic-osc-agent' THEN RETURN NULL; END IF;
    SELECT * INTO parent FROM case_ledger.cases WHERE id=(p->>'id')::uuid FOR UPDATE;
    IF NOT FOUND OR case_ledger.incident_action(p) IS DISTINCT FROM 'close' THEN RETURN NULL; END IF;
    SELECT * INTO prior FROM case_ledger.local_workflow_actions WHERE case_id=parent.id
        AND actor_ref=p->>'actor' AND idempotency_key=p->>'key';
    IF FOUND THEN
        IF prior.request IS DISTINCT FROM command THEN RAISE EXCEPTION 'Key conflict' USING ERRCODE='HC001'; END IF;
        RETURN jsonb_build_object('inserted',false,'response',prior.response);
    END IF;
    IF parent.version IS DISTINCT FROM (command->>'expected_version')::bigint THEN
        RAISE EXCEPTION 'Case version changed' USING ERRCODE='HC005';
    END IF;
    IF parent.status<>'IN_PROGRESS' OR command->>'action' IS DISTINCT FROM 'transition'
        OR command->>'target' IS DISTINCT FROM 'resolved'
        OR command->>'evidence' IS DISTINCT FROM 'synthetic-access-restored'
        OR receipt->>'status' IS DISTINCT FROM 'CLOSED_RESOLVED'
        OR EXISTS(SELECT FROM case_ledger.case_links WHERE child_id=parent.id)
    THEN RAISE EXCEPTION 'Ineligible incident' USING ERRCODE='HC006'; END IF;
    -- Lock the full direct family before checking classifications, owners and current outcomes.
    PERFORM c.id FROM case_ledger.cases c JOIN case_ledger.case_links l ON l.child_id=c.id
    WHERE l.parent_id=parent.id ORDER BY c.id FOR UPDATE OF c;
    IF EXISTS (
        SELECT FROM case_ledger.case_links l JOIN case_ledger.cases c ON c.id=l.child_id
        LEFT JOIN case_ledger.confirmed_incident_members m USING(parent_id,child_id)
        LEFT JOIN case_ledger.local_workflows w ON w.case_id=c.id
        WHERE l.parent_id=parent.id AND (m.child_id IS NULL OR w.case_id IS NULL
            OR c.data_classification<>'internal' OR c.osc_owner_ref<>parent.osc_owner_ref
            OR c.source_system<>parent.source_system OR c.status='WITHDRAWN'
            OR EXISTS(SELECT FROM case_ledger.case_links nested WHERE nested.parent_id=c.id)
            OR EXISTS(SELECT FROM case_ledger.audit a WHERE a.case_id=c.id AND a.occurred_at>at_time))
    ) THEN RAISE EXCEPTION 'Ineligible incident' USING ERRCODE='HC006'; END IF;
    FOR child IN SELECT c.* FROM case_ledger.cases c JOIN case_ledger.confirmed_incident_members m ON m.child_id=c.id
        WHERE m.parent_id=parent.id AND c.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED') ORDER BY c.id
    LOOP
        PERFORM case_ledger.append_incident_event(child,p->>'actor','agent','incident-' || correlation,
            jsonb_build_object('action','incident_child_close','parent',parent.id),
            '{"contract":4,"incident":"child_close"}',jsonb_build_object('status','CLOSED_RESOLVED','version',child.version+1),
            at_time,correlation,'CLOSED_RESOLVED','Closure through parent incident');
        INSERT INTO case_ledger.incident_child_closures VALUES(child.id,child.version+1);
        IF NOT FOUND THEN RAISE EXCEPTION 'Missing incident closure marker'; END IF;
    END LOOP;
    PERFORM case_ledger.append_incident_event(parent,p->>'actor','agent',p->>'key',command,
        '{"contract":4,"incident":"parent_close"}',receipt,at_time,correlation,'CLOSED_RESOLVED','Shared incident resolved');
    RETURN jsonb_build_object('inserted',true,'response',receipt);
END;
$$;

CREATE FUNCTION case_ledger.reopen_incident_child(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    child case_ledger.cases; prior case_ledger.local_workflow_actions; receipt jsonb;
BEGIN
    PERFORM pg_advisory_xact_lock(182190,20);
    SELECT * INTO child FROM case_ledger.cases c WHERE c.id=(p->>'id')::uuid
        AND p->>'role'='requester' AND c.requester_ref=p->>'actor' AND c.data_classification='internal'
        AND c.osc_owner_ref='synthetic-osc-queue' AND c.source_system='help-connect'
        AND EXISTS(SELECT FROM case_ledger.incident_child_closures x WHERE x.child_id=c.id) FOR UPDATE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO prior FROM case_ledger.local_workflow_actions WHERE case_id=child.id
        AND actor_ref=p->>'actor' AND idempotency_key=p->>'key';
    IF FOUND THEN
        IF prior.outcome->>'incident' IS DISTINCT FROM 'child_reopen' THEN
            RAISE EXCEPTION 'Key conflict' USING ERRCODE='HC001';
        END IF;
        RETURN prior.response;
    END IF;
    IF case_ledger.incident_action(p) IS DISTINCT FROM 'reopen' THEN
        RAISE EXCEPTION 'Ineligible case' USING ERRCODE='HC006';
    END IF;
    receipt:=jsonb_build_object('status','REOPENED','version',child.version+1);
    INSERT INTO case_ledger.incident_child_reopenings VALUES(child.id,child.version+1);
    IF NOT FOUND THEN RAISE EXCEPTION 'Missing incident reopening marker'; END IF;
    PERFORM case_ledger.append_incident_event(child,p->>'actor','requester',p->>'key',
        jsonb_build_object('action','transition','target','reopened','expected_version',child.version,
            'reason','Requester reported the incident fix did not resolve their case'),
        '{"contract":4,"incident":"child_reopen"}',receipt,clock_timestamp(),(p->>'correlation')::uuid,
        'REOPENED','Requester reopened after incident closure');
    RETURN receipt;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.incident_action(jsonb),
    case_ledger.close_shared_incident(jsonb),case_ledger.reopen_incident_child(jsonb),
    case_ledger.append_incident_event(case_ledger.cases,text,text,text,jsonb,jsonb,jsonb,timestamptz,uuid,text,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.incident_action(jsonb),
    case_ledger.close_shared_incident(jsonb),case_ledger.reopen_incident_child(jsonb) TO helpconnect_case_api;
COMMIT;
