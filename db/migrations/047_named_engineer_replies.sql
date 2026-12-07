BEGIN;

-- The disposable pilot owner supplies the roster and assignments. The application
-- role has no table access and cannot grant itself an assignment or audience.
CREATE TABLE case_ledger.pilot_it_staff (
    person_ref text PRIMARY KEY, display_name text NOT NULL, enabled boolean NOT NULL
);
CREATE TABLE case_ledger.pilot_it_assignments (
    sequence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    id uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    case_id uuid NOT NULL REFERENCES case_ledger.cases,
    requester_ref text NOT NULL,
    scope text NOT NULL CHECK (scope IN ('case','task')),
    person_ref text REFERENCES case_ledger.pilot_it_staff,
    audience text NOT NULL CHECK (audience IN ('staff','requester')),
    workflow_version bigint NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX pilot_latest_it_assignment ON case_ledger.pilot_it_assignments(case_id,scope,sequence DESC);
CREATE FUNCTION case_ledger.lock_pilot_assignment_case() RETURNS trigger LANGUAGE plpgsql
SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM FROM case_ledger.cases WHERE id=NEW.case_id FOR UPDATE;
    RETURN NEW;
END;
$$;
CREATE TRIGGER lock_it_assignment BEFORE INSERT ON case_ledger.pilot_it_assignments
    FOR EACH ROW EXECUTE FUNCTION case_ledger.lock_pilot_assignment_case();
CREATE TRIGGER preserve_it_assignments BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.pilot_it_assignments
    FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE FUNCTION case_ledger.end_pilot_it_assignments() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    INSERT INTO case_ledger.pilot_it_assignments(case_id,requester_ref,scope,person_ref,audience,workflow_version)
        SELECT case_id,requester_ref,scope,NULL,'staff',workflow_version FROM (
            SELECT DISTINCT ON (scope) * FROM case_ledger.pilot_it_assignments
            WHERE case_id=NEW.id ORDER BY scope,sequence DESC
        ) latest WHERE person_ref IS NOT NULL;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.end_pilot_it_assignments() FROM PUBLIC;
CREATE TRIGGER end_pilot_it_assignments AFTER UPDATE ON case_ledger.cases FOR EACH ROW
    WHEN (OLD.osc_owner_ref IS DISTINCT FROM NEW.osc_owner_ref OR OLD.requester_ref IS DISTINCT FROM NEW.requester_ref
        OR OLD.data_classification IS DISTINCT FROM NEW.data_classification
        OR (NEW.status IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN','RESOLVED') AND OLD.status<>NEW.status))
    EXECUTE FUNCTION case_ledger.end_pilot_it_assignments();

CREATE TABLE case_ledger.pilot_it_replies (
    message_id uuid PRIMARY KEY REFERENCES case_ledger.case_messages(message_id),
    assignment_id uuid NOT NULL REFERENCES case_ledger.pilot_it_assignments(id),
    author_name text NOT NULL, correlation_id uuid NOT NULL UNIQUE
);
CREATE TRIGGER preserve_it_replies BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.pilot_it_replies
    FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE VIEW case_ledger.active_pilot_it_work AS
SELECT a.id,a.case_id,a.scope,a.person_ref,s.display_name
FROM case_ledger.pilot_it_assignments a JOIN case_ledger.pilot_it_staff s USING(person_ref)
JOIN case_ledger.cases c ON c.id=a.case_id AND c.requester_ref=a.requester_ref
WHERE s.enabled AND a.audience='requester' AND c.data_classification='internal' AND c.source_system='help-connect'
  AND c.requester_ref IN ('synthetic-person-a','synthetic-person-b')
  AND c.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN','RESOLVED')
  AND NOT EXISTS (SELECT FROM case_ledger.pilot_it_assignments newer
      WHERE newer.case_id=a.case_id AND newer.scope=a.scope AND newer.sequence>a.sequence)
  AND ((a.scope='case' AND c.osc_owner_ref='synthetic-it-queue')
    OR (a.scope='task' AND c.osc_owner_ref='synthetic-osc-queue'
        AND EXISTS (SELECT FROM case_ledger.local_workflows w WHERE w.case_id=c.id
            AND w.policy->>'department_workspace'='1' AND w.policy->'tasks' ? 'it'
            AND ((a.workflow_version=0 AND coalesce(w.policy#>'{tasks,it,prerequisites}','[]')='[]'
                AND w.policy#>>'{tasks,it,connector}' IS NULL)
                OR EXISTS (SELECT FROM case_ledger.local_workflow_actions started
                    WHERE started.case_id=c.id AND started.version=a.workflow_version
                    AND started.request->>'department'='it' AND started.request->>'action'='start'
                    AND started.response#>>'{task,status}'='in_progress' AND started.outcome->>'contract'='4')))
        AND a.workflow_version=coalesce((SELECT max(version) FROM case_ledger.local_workflow_actions
            WHERE case_id=c.id),0)));

CREATE FUNCTION case_ledger.pilot_engineer_work(p jsonb) RETURNS jsonb LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    assigned case_ledger.active_pilot_it_work%ROWTYPE;
    target case_ledger.cases%ROWTYPE;
    saved case_ledger.case_messages%ROWTYPE;
    prior case_ledger.pilot_it_replies%ROWTYPE;
    staff_name text;
    correlation uuid := (p->>'correlation')::uuid;
BEGIN
    IF p->>'role' IS DISTINCT FROM 'pilot-engineer' THEN RETURN NULL; END IF;
    SELECT display_name INTO staff_name FROM case_ledger.pilot_it_staff
        WHERE person_ref=p->>'actor' AND enabled FOR SHARE;
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF NOT p ? 'assignment' THEN
        RETURN jsonb_build_object('author',staff_name,'assignments',(SELECT coalesce(jsonb_agg(
            jsonb_build_object('id',id,'case_id',case_id,'scope',scope) ORDER BY scope,case_id),'[]')
            FROM case_ledger.active_pilot_it_work WHERE person_ref=p->>'actor'));
    END IF;
    SELECT c.* INTO target FROM case_ledger.cases c JOIN case_ledger.pilot_it_assignments a ON c.id=a.case_id
      WHERE a.id=(p->>'assignment')::uuid AND a.person_ref=p->>'actor' FOR UPDATE OF c;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO assigned FROM case_ledger.active_pilot_it_work
        WHERE id=(p->>'assignment')::uuid AND person_ref=p->>'actor';
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO saved FROM case_ledger.case_messages WHERE case_id=target.id
        AND actor_ref=p->>'actor' AND command_key=p->>'key';
    IF FOUND THEN
        SELECT * INTO STRICT prior FROM case_ledger.pilot_it_replies WHERE message_id=saved.message_id;
        IF prior.assignment_id<>assigned.id THEN RETURN NULL; END IF;
        IF NOT p ? 'receipt' AND saved.body IS DISTINCT FROM p->>'text' THEN
            RAISE EXCEPTION 'Conflicting reply retry' USING ERRCODE='HC001';
        END IF;
        correlation := prior.correlation_id;
    ELSIF p ? 'receipt' THEN
        RETURN jsonb_build_object('id',NULL);
    ELSE
        INSERT INTO case_ledger.case_messages(case_id,actor_ref,author_role,command_key,kind,body)
            VALUES(target.id,assigned.person_ref,'pilot-engineer',p->>'key','reply',p->>'text')
            RETURNING * INTO STRICT saved;
        INSERT INTO case_ledger.pilot_it_replies VALUES(saved.message_id,assigned.id,staff_name,correlation);
        IF NOT FOUND THEN RAISE EXCEPTION 'Missing reply attribution'; END IF;
        INSERT INTO case_ledger.audit(case_id,actor_ref,acting_role,requester_ref,source_system,correlation_id,
            previous_status,new_status,policy_version,reason,occurred_at)
        VALUES(target.id,assigned.person_ref,'pilot-engineer',target.requester_ref,target.source_system,correlation,
            target.status,target.status,'local-named-it-v1','reply',saved.recorded_at);
        INSERT INTO case_ledger.outbox(subject_ref,event_type,schema_version,source_system,correlation_id,
            data_classification,payload,occurred_at)
        VALUES(target.id,'case.conversation','1.0',target.source_system,correlation,
            target.data_classification,jsonb_build_object('message_id',saved.message_id),saved.recorded_at);
    END IF;
    IF (SELECT count(*) FROM case_ledger.audit a JOIN case_ledger.outbox e ON e.correlation_id=a.correlation_id
        AND e.subject_ref=a.case_id AND e.occurred_at=a.occurred_at WHERE a.correlation_id=correlation
        AND a.case_id=target.id AND a.actor_ref=assigned.person_ref AND a.acting_role='pilot-engineer'
        AND a.requester_ref=target.requester_ref AND a.reason='reply' AND a.occurred_at=saved.recorded_at
        AND a.source_system=target.source_system AND e.source_system=a.source_system
        AND e.data_classification=target.data_classification AND e.schema_version='1.0'
        AND saved.author_role='pilot-engineer' AND saved.kind='reply'
        AND e.event_type='case.conversation' AND e.payload=jsonb_build_object('message_id',saved.message_id))<>1 THEN
        RAISE EXCEPTION 'Incomplete engineer reply receipt';
    END IF;
    RETURN jsonb_build_object('id',saved.message_id);
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.pilot_engineer_work(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.pilot_engineer_work(jsonb) TO helpconnect_case_api;

-- Preserve the conversation function's original privacy checks and ordering.
ALTER FUNCTION case_ledger.case_conversation(jsonb) RENAME TO before_named_it_conversation;
REVOKE ALL ON FUNCTION case_ledger.before_named_it_conversation(jsonb) FROM helpconnect_case_api;
CREATE FUNCTION case_ledger.case_conversation(p jsonb) RETURNS jsonb LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    result jsonb := case_ledger.before_named_it_conversation(p);
BEGIN
    IF result IS NULL OR jsonb_typeof(result)<>'array' THEN RETURN result; END IF;
    RETURN (SELECT coalesce(jsonb_agg(CASE WHEN r.message_id IS NULL THEN item ELSE
        item || jsonb_build_object('author',r.author_name,'team','IT') END ORDER BY position),'[]')
        FROM jsonb_array_elements(result) WITH ORDINALITY AS visible(item,position)
        LEFT JOIN case_ledger.pilot_it_replies r ON r.message_id=(item->>'id')::uuid);
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.case_conversation(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.case_conversation(jsonb) TO helpconnect_case_api;

-- Keep existing notification rules and expose this separate authorised producer.
DO $$ BEGIN
    EXECUTE 'CREATE VIEW case_ledger.before_named_it_notification_events AS ' ||
        pg_get_viewdef('case_ledger.notification_events'::regclass);
END $$;
CREATE OR REPLACE VIEW case_ledger.notification_events AS
SELECT * FROM case_ledger.before_named_it_notification_events
UNION ALL
SELECT e.event_id,c.id,c.requester_ref,e.occurred_at,'update:' || e.correlation_id
FROM case_ledger.pilot_it_replies r JOIN case_ledger.pilot_it_assignments g ON g.id=r.assignment_id
JOIN case_ledger.cases c ON c.id=g.case_id AND c.requester_ref=g.requester_ref
JOIN case_ledger.case_messages m ON m.case_id=c.id AND m.message_id=r.message_id AND m.actor_ref=g.person_ref
JOIN case_ledger.outbox e ON e.subject_ref=c.id AND e.correlation_id=r.correlation_id AND e.occurred_at=m.recorded_at
JOIN case_ledger.audit a ON a.case_id=c.id AND a.correlation_id=e.correlation_id AND a.occurred_at=e.occurred_at
JOIN case_ledger.service_notification_rules rule ON rule.enabled AND rule.kind='reply'
WHERE g.audience='requester' AND c.data_classification='internal' AND e.data_classification=c.data_classification
AND c.source_system='help-connect' AND e.source_system=c.source_system AND a.source_system=c.source_system
AND c.requester_ref IN ('synthetic-person-a','synthetic-person-b') AND a.requester_ref=c.requester_ref
AND m.author_role='pilot-engineer' AND m.kind='reply' AND a.actor_ref=m.actor_ref AND a.acting_role=m.author_role
AND a.reason=m.kind AND e.event_type='case.conversation' AND e.schema_version='1.0'
AND e.payload=jsonb_build_object('message_id',m.message_id);
COMMIT;
