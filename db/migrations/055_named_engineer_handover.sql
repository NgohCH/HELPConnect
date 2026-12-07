BEGIN;

CREATE TABLE case_ledger.pilot_it_handovers (
    previous_id uuid PRIMARY KEY REFERENCES case_ledger.pilot_it_assignments(id),
    next_id uuid NOT NULL UNIQUE REFERENCES case_ledger.pilot_it_assignments(id),
    command_key text NOT NULL,
    actor_ref text NOT NULL,
    reason text NOT NULL CHECK (octet_length(reason) BETWEEN 1 AND 400),
    correlation_id uuid NOT NULL UNIQUE
);
CREATE TRIGGER preserve_it_handovers BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.pilot_it_handovers
    FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

-- Named IT assignments confer access only inside the current case and task scope.
-- Confidentiality does not change which history the approved participants receive.
CREATE VIEW case_ledger.pilot_it_handover_targets AS
SELECT a.*
FROM case_ledger.pilot_it_assignments a
JOIN case_ledger.cases c ON c.id=a.case_id AND c.requester_ref=a.requester_ref
WHERE a.person_ref IS NOT NULL AND c.source_system='help-connect'
  AND c.requester_ref IN ('synthetic-person-a','synthetic-person-b')
  AND c.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN','RESOLVED')
  AND NOT EXISTS (SELECT FROM case_ledger.pilot_it_assignments newer
      WHERE newer.case_id=a.case_id AND newer.scope=a.scope AND newer.sequence>a.sequence)
  AND ((a.scope='case' AND c.osc_owner_ref='synthetic-it-queue')
    OR (a.scope='task' AND (
        (c.data_classification='internal' AND c.osc_owner_ref='synthetic-osc-queue')
        OR (c.data_classification='restricted' AND c.osc_owner_ref='synthetic-restricted-osc'))
        AND EXISTS (SELECT FROM case_ledger.local_workflows w WHERE w.case_id=c.id
            AND w.policy->>'department_workspace'='1' AND w.policy->'tasks' ? 'it'
            AND ((a.workflow_version=0 AND coalesce(w.policy#>'{tasks,it,prerequisites}','[]')='[]'
                AND w.policy#>>'{tasks,it,connector}' IS NULL)
                OR EXISTS (SELECT FROM case_ledger.local_workflow_actions started
                    WHERE started.case_id=c.id AND started.version=a.workflow_version
                    AND started.request->>'department'='it' AND started.request->>'action'='start'
                    AND started.response#>>'{task,status}'='in_progress' AND started.outcome->>'contract'='4')))
        AND (a.workflow_version=coalesce((SELECT max(version)
            FROM case_ledger.local_workflow_actions WHERE case_id=c.id),0)
            OR EXISTS (SELECT FROM case_ledger.pilot_it_handovers h WHERE h.next_id=a.id))
        AND NOT EXISTS (SELECT FROM case_ledger.local_workflow_actions history
            WHERE history.case_id=c.id AND history.outcome->'contract' IS DISTINCT FROM
                CASE WHEN history.request->>'action'='connector_result' THEN '3'::jsonb ELSE '4'::jsonb END)));

CREATE VIEW case_ledger.pilot_it_continuity AS
SELECT current.id,current.case_id,current.scope,current.person_ref,'assignee'::text AS access
FROM case_ledger.pilot_it_handover_targets current
JOIN case_ledger.pilot_it_handovers h ON h.next_id=current.id
UNION ALL
SELECT prior.id,current.case_id,current.scope,prior.person_ref,'watcher'
FROM case_ledger.pilot_it_handover_targets current
JOIN case_ledger.pilot_it_handovers latest ON latest.next_id=current.id
JOIN case_ledger.pilot_it_assignments prior ON prior.case_id=current.case_id AND prior.scope=current.scope
JOIN case_ledger.pilot_it_handovers h ON h.previous_id=prior.id
WHERE prior.sequence<current.sequence AND prior.person_ref<>current.person_ref
  AND NOT EXISTS (SELECT FROM case_ledger.pilot_it_assignments ended
      WHERE ended.case_id=prior.case_id AND ended.scope=prior.scope
        AND ended.person_ref IS NULL AND ended.sequence>prior.sequence)
  AND NOT EXISTS (SELECT FROM case_ledger.pilot_it_assignments newer
      JOIN case_ledger.pilot_it_handovers transferred ON transferred.previous_id=newer.id
      WHERE newer.case_id=prior.case_id AND newer.scope=prior.scope
        AND newer.person_ref=prior.person_ref AND newer.sequence>prior.sequence);

CREATE VIEW case_ledger.pilot_it_reply_targets AS
SELECT a.id,a.case_id,a.scope,a.person_ref,s.display_name
FROM case_ledger.pilot_it_handover_targets a
JOIN case_ledger.pilot_it_handovers h ON h.next_id=a.id
JOIN case_ledger.pilot_it_staff s ON s.person_ref=a.person_ref AND s.enabled
JOIN case_ledger.cases c ON c.id=a.case_id AND c.data_classification='internal'
WHERE a.audience='requester';

ALTER VIEW case_ledger.active_pilot_it_work RENAME TO active_pilot_it_work_before_handover;
CREATE VIEW case_ledger.active_pilot_it_work AS
SELECT * FROM case_ledger.active_pilot_it_work_before_handover
UNION
SELECT * FROM case_ledger.pilot_it_reply_targets;

CREATE FUNCTION case_ledger.pilot_it_handover(p jsonb) RETURNS jsonb LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    target case_ledger.cases%ROWTYPE;
    current case_ledger.pilot_it_assignments%ROWTYPE;
    incoming case_ledger.pilot_it_assignments%ROWTYPE;
    prior case_ledger.pilot_it_handovers%ROWTYPE;
    correlation uuid := (p->>'correlation')::uuid;
BEGIN
    IF p->>'role' IS DISTINCT FROM 'pilot-it-coordinator'
        OR p->>'actor' IS DISTINCT FROM 'synthetic-it-coordinator' THEN RETURN NULL; END IF;
    IF NOT p ? 'assignment' THEN
        RETURN jsonb_build_object('assignments',(SELECT coalesce(jsonb_agg(
            jsonb_build_object('id',a.id,'case_id',a.case_id,'scope',a.scope,'person',a.person_ref)
            ORDER BY a.scope,a.case_id),'[]') FROM case_ledger.pilot_it_handover_targets a),
            'staff',(SELECT coalesce(jsonb_agg(jsonb_build_object('id',person_ref,'name',display_name)
                ORDER BY display_name),'[]') FROM case_ledger.pilot_it_staff WHERE enabled));
    END IF;

    SELECT c.* INTO target FROM case_ledger.cases c
    JOIN case_ledger.pilot_it_assignments a ON a.case_id=c.id
    WHERE a.id=(p->>'assignment')::uuid FOR UPDATE OF c;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO current FROM case_ledger.pilot_it_assignments WHERE id=(p->>'assignment')::uuid;
    SELECT * INTO prior FROM case_ledger.pilot_it_handovers WHERE previous_id=current.id;
    IF FOUND THEN
        SELECT * INTO STRICT incoming FROM case_ledger.pilot_it_assignments WHERE id=prior.next_id;
        IF NOT EXISTS (SELECT FROM case_ledger.pilot_it_handover_targets latest
            WHERE latest.case_id=current.case_id AND latest.scope=current.scope)
            OR EXISTS (SELECT FROM case_ledger.pilot_it_assignments ended
                WHERE ended.case_id=current.case_id AND ended.scope=current.scope
                  AND ended.sequence>current.sequence AND ended.person_ref IS NULL) THEN RETURN NULL; END IF;
        IF prior.command_key IS DISTINCT FROM p->>'key' OR incoming.person_ref IS DISTINCT FROM p->>'assignee'
            OR prior.reason IS DISTINCT FROM p->>'reason' THEN
            RAISE EXCEPTION 'Stale engineer assignment' USING ERRCODE='HC001';
        END IF;
        correlation := prior.correlation_id;
    ELSE
        IF NOT EXISTS (SELECT FROM case_ledger.pilot_it_handover_targets a WHERE a.id=current.id) THEN
            RETURN NULL;
        END IF;
        IF current.person_ref IS NOT DISTINCT FROM p->>'assignee' THEN
            RAISE EXCEPTION 'Assignee unchanged' USING ERRCODE='HC001';
        END IF;
        PERFORM FROM case_ledger.pilot_it_staff WHERE person_ref=p->>'assignee' AND enabled FOR SHARE;
        IF NOT FOUND THEN RETURN NULL; END IF;
        INSERT INTO case_ledger.pilot_it_assignments(case_id,requester_ref,scope,person_ref,audience,workflow_version)
            VALUES(current.case_id,current.requester_ref,current.scope,p->>'assignee',current.audience,current.workflow_version)
            RETURNING * INTO STRICT incoming;
        INSERT INTO case_ledger.pilot_it_handovers VALUES(current.id,incoming.id,p->>'key',p->>'actor',p->>'reason',correlation);
        IF NOT FOUND THEN RAISE EXCEPTION 'Missing engineer handover'; END IF;
        INSERT INTO case_ledger.audit(case_id,actor_ref,acting_role,requester_ref,source_system,correlation_id,
            previous_status,new_status,policy_version,reason,occurred_at)
        VALUES(target.id,p->>'actor',p->>'role',target.requester_ref,target.source_system,correlation,
            target.status,target.status,'local-named-it-handover-v1',p->>'reason',incoming.recorded_at);
    END IF;
    IF NOT EXISTS (SELECT FROM case_ledger.audit a WHERE a.correlation_id=correlation AND a.case_id=target.id
            AND a.actor_ref=p->>'actor' AND a.acting_role=p->>'role' AND a.requester_ref=target.requester_ref
            AND a.occurred_at=incoming.recorded_at AND a.reason=p->>'reason') THEN
        RAISE EXCEPTION 'Missing engineer handover audit';
    END IF;
    RETURN jsonb_build_object('id',incoming.id,'case_id',incoming.case_id,'scope',incoming.scope);
END;
$$;

CREATE FUNCTION case_ledger.pilot_engineer_continuity(p jsonb) RETURNS jsonb LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    target case_ledger.cases%ROWTYPE;
    permission case_ledger.pilot_it_continuity%ROWTYPE;
    saved case_ledger.case_messages%ROWTYPE;
    staff_name text;
    actor text := p->>'actor';
    operation text := p->>'operation';
    correlation uuid := (p->>'correlation')::uuid;
BEGIN
    IF p->>'role' IS DISTINCT FROM 'pilot-engineer' THEN RETURN NULL; END IF;
    SELECT display_name INTO staff_name FROM case_ledger.pilot_it_staff
        WHERE person_ref=actor AND enabled FOR SHARE;
    IF NOT FOUND THEN RETURN NULL; END IF;

    IF operation='work' THEN
        RETURN jsonb_build_object('author',staff_name,'assignments',(
            SELECT coalesce(jsonb_agg(jsonb_build_object(
                'id',id,'case_id',case_id,'scope',scope,'access',access,
                'history',access IS NOT NULL,'can_reply',can_reply) ORDER BY scope,case_id),'[]')
            FROM (
                SELECT c.id,c.case_id,c.scope,c.access,r.id IS NOT NULL AS can_reply
                FROM case_ledger.pilot_it_continuity c
                LEFT JOIN case_ledger.active_pilot_it_work r ON r.id=c.id
                WHERE c.person_ref=actor
                UNION ALL
                SELECT r.id,r.case_id,r.scope,NULL,true FROM case_ledger.active_pilot_it_work r
                WHERE r.person_ref=actor AND NOT EXISTS (SELECT FROM case_ledger.pilot_it_continuity c WHERE c.id=r.id)
            ) visible));
    END IF;

    SELECT c.* INTO target FROM case_ledger.cases c
    JOIN case_ledger.pilot_it_assignments a ON a.case_id=c.id
    WHERE a.id=(p->>'assignment')::uuid AND a.person_ref=actor FOR UPDATE OF c;
    IF NOT FOUND THEN RETURN NULL; END IF;
    SELECT * INTO permission FROM case_ledger.pilot_it_continuity
        WHERE id=(p->>'assignment')::uuid AND person_ref=actor;
    IF NOT FOUND THEN RETURN NULL; END IF;

    IF operation='task' THEN
        IF permission.access <> 'assignee' OR permission.scope <> 'task' THEN RETURN NULL; END IF;
        RETURN jsonb_build_object('case_id',target.id);
    END IF;

    IF operation='conversation' THEN
        IF target.data_classification='restricted' THEN
            INSERT INTO case_ledger.audit(case_id,actor_ref,acting_role,requester_ref,source_system,correlation_id,
                previous_status,new_status,policy_version,reason,occurred_at)
            VALUES(target.id,actor,p->>'role',target.requester_ref,target.source_system,correlation,
                target.status,target.status,'local-named-it-handover-v1','restricted engineer history read',clock_timestamp());
            IF NOT FOUND THEN RAISE EXCEPTION 'Missing restricted engineer read audit'; END IF;
        END IF;
        RETURN jsonb_build_object('case_id',target.id,'status',target.status,'owner',target.osc_owner_ref,
            'access',permission.access,'scope',permission.scope,'version',target.version,
            'completion_evidence',EXISTS (SELECT FROM case_ledger.local_workflows w
                CROSS JOIN LATERAL jsonb_each(w.policy->'tasks') downstream
                WHERE w.case_id=target.id AND downstream.value->'prerequisites' ? 'it'),
            'issue',coalesce(target.corrected_text,target.submission->>'text'),
            'category',target.submission->'category','answers',target.submission->'answers',
            'service_targets',case_ledger.service_targets(target.id,statement_timestamp()),
            'case_activity',(
                SELECT coalesce(jsonb_agg(jsonb_build_object('version',a.new_version,'author',a.actor_ref,
                    'at',a.occurred_at,'from',a.previous_status,'to',a.new_status,'reason',a.reason)
                    ORDER BY a.occurred_at,a.id),'[]')
                FROM case_ledger.audit a WHERE a.case_id=target.id AND (
                    a.new_version > a.previous_version
                    OR EXISTS (SELECT FROM case_ledger.pilot_it_handovers h WHERE h.correlation_id=a.correlation_id))),
            'messages',(
                SELECT coalesce(jsonb_agg(jsonb_build_object('id',m.message_id,'kind',m.kind,
                    'text',m.body,'at',m.recorded_at,'proposal',m.proposal,
                    'author',coalesce(r.author_name,CASE m.author_role WHEN 'requester' THEN 'Student'
                        WHEN 'system' THEN 'Automatic service' ELSE 'OSC' END))
                    ORDER BY m.sequence),'[]')
                FROM case_ledger.case_messages m
                LEFT JOIN case_ledger.pilot_it_replies r ON r.message_id=m.message_id
                WHERE m.case_id=target.id),
            'task_history',(
                SELECT coalesce(jsonb_agg(jsonb_build_object('version',a.version,'author',a.actor_ref,'at',a.occurred_at,
                    'department',a.request->>'department','action',a.request->>'action','reason',a.request->>'reason',
                    'next_action',a.request->>'next_action','result',a.response#>>'{task,status}',
                    'deadline',a.response#>>'{task,deadline}')
                    ORDER BY a.version),'[]')
                FROM case_ledger.local_workflow_actions a
                WHERE a.case_id=target.id AND a.request ? 'department'));
    END IF;

    IF operation IS DISTINCT FROM 'assistance' OR permission.access<>'watcher' THEN RETURN NULL; END IF;
    SELECT * INTO saved FROM case_ledger.case_messages
        WHERE case_id=target.id AND actor_ref=actor AND command_key=p->>'key';
    IF FOUND THEN
        IF saved.kind<>'internal_note' OR saved.body IS DISTINCT FROM p->>'text' OR NOT EXISTS (
            SELECT FROM case_ledger.pilot_it_replies r
            WHERE r.message_id=saved.message_id AND r.assignment_id=permission.id) THEN
            RAISE EXCEPTION 'Conflicting assistance retry' USING ERRCODE='HC001';
        END IF;
    ELSE
        INSERT INTO case_ledger.case_messages(case_id,actor_ref,author_role,command_key,kind,body)
            VALUES(target.id,actor,p->>'role',p->>'key','internal_note',p->>'text')
            RETURNING * INTO STRICT saved;
        -- Same author attribution as named public replies. Notification projection
        -- already admits only kind=reply with a matching public event.
        INSERT INTO case_ledger.pilot_it_replies VALUES(saved.message_id,permission.id,staff_name,correlation);
        IF NOT FOUND THEN RAISE EXCEPTION 'Missing assistance attribution'; END IF;
        INSERT INTO case_ledger.audit(case_id,actor_ref,acting_role,requester_ref,source_system,correlation_id,
            previous_status,new_status,policy_version,reason,occurred_at)
        VALUES(target.id,actor,p->>'role',target.requester_ref,target.source_system,correlation,
            target.status,target.status,'local-named-it-handover-v1','engineer watcher assistance',saved.recorded_at);
        IF NOT FOUND THEN RAISE EXCEPTION 'Missing assistance audit'; END IF;
    END IF;
    RETURN jsonb_build_object('id',saved.message_id);
END;
$$;

REVOKE ALL ON FUNCTION case_ledger.pilot_it_handover(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION case_ledger.pilot_engineer_continuity(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.pilot_it_handover(jsonb) TO helpconnect_case_api;
GRANT EXECUTE ON FUNCTION case_ledger.pilot_engineer_continuity(jsonb) TO helpconnect_case_api;

CREATE TABLE case_ledger.named_it_checks (
    case_id uuid NOT NULL,
    origin_version bigint NOT NULL,
    correlation_id uuid NOT NULL UNIQUE,
    requester_ref text NOT NULL,
    data_classification text NOT NULL,
    created_at timestamptz NOT NULL,
    completed_version bigint CHECK (completed_version > origin_version),
    PRIMARY KEY (case_id, origin_version),
    FOREIGN KEY (case_id, origin_version) REFERENCES case_ledger.local_workflow_actions(case_id, version),
    FOREIGN KEY (case_id, completed_version) REFERENCES case_ledger.local_workflow_actions(case_id, version)
);
CREATE INDEX named_it_checks_pending_order ON case_ledger.named_it_checks(created_at, correlation_id)
    WHERE completed_version IS NULL;

CREATE VIEW case_ledger.pending_named_it_checks AS
SELECT w.* FROM case_ledger.named_it_checks w
JOIN case_ledger.cases c ON c.id=w.case_id AND c.requester_ref=w.requester_ref
    AND c.data_classification=w.data_classification
WHERE w.completed_version IS NULL AND c.source_system='help-connect'
    AND c.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN','RESOLVED')
    AND (c.data_classification,c.osc_owner_ref) IN (
        ('internal','synthetic-osc-queue'),('restricted','synthetic-restricted-osc'))
    AND NOT EXISTS (SELECT FROM case_ledger.local_workflow_actions newer_cycle
        WHERE newer_cycle.case_id=w.case_id AND newer_cycle.version>w.origin_version
          AND newer_cycle.request->>'action'='transition' AND newer_cycle.request->>'target'='reopened');


CREATE FUNCTION case_ledger.named_it_task_receipt(p jsonb) RETURNS boolean
LANGUAGE sql SET search_path=pg_catalog,pg_temp AS $$
    SELECT count(*)=1 FROM case_ledger.local_workflow_actions w
    JOIN case_ledger.cases c ON c.id=w.case_id
    JOIN case_ledger.audit a ON a.case_id=w.case_id AND a.actor_ref=w.actor_ref AND a.acting_role=p->>'role'
        AND a.occurred_at=w.occurred_at AND a.previous_version=w.version-1
        AND a.new_version=w.version AND a.source_system=c.source_system
        AND a.previous_status=a.new_status AND a.requester_ref=c.requester_ref
        AND a.policy_version=CASE WHEN p->>'role'='connector' THEN 'T005-SLA-LOCAL-v1' ELSE 'T005-OLA-LOCAL-v1' END
        AND a.reason=coalesce(w.request->>'reason', w.request->>'action')
    JOIN case_ledger.outbox e ON e.subject_ref=c.id AND e.correlation_id=a.correlation_id
        AND e.occurred_at=a.occurred_at AND e.event_type='case.workflow_updated' AND e.schema_version='1.0'
        AND e.payload=jsonb_build_object('version',w.version) AND e.data_classification=c.data_classification
        AND e.source_system=c.source_system
    WHERE w.case_id=(p->>'id')::uuid AND w.actor_ref=p->>'actor' AND w.idempotency_key=p->>'key'
        AND w.request=p->'request'
        AND (w.response->'version'=to_jsonb(w.version) OR (p->>'role'='connector' AND w.response='{}'))
        AND c.version>=w.version AND (NOT p ? 'outcome' OR (c.version=w.version AND c.status=a.new_status))
        AND (NOT w.outcome ? 'dispatch' OR EXISTS (
            SELECT FROM case_ledger.named_it_checks q WHERE q.case_id=w.case_id AND q.origin_version=w.version
                AND q.correlation_id=a.correlation_id AND q.requester_ref=c.requester_ref
                AND q.data_classification=c.data_classification AND q.created_at=w.occurred_at))
        AND (NOT p ? 'outcome' OR (w.outcome,w.response,a.new_status,a.correlation_id)
            IS NOT DISTINCT FROM (p->'outcome',p->'response',p->>'status',(p->>'correlation')::uuid))
$$;
REVOKE ALL ON FUNCTION case_ledger.named_it_task_receipt(jsonb) FROM PUBLIC;

ALTER FUNCTION case_ledger.department_workspace(jsonb) RENAME TO department_workspace_before_named_it;
REVOKE ALL ON FUNCTION case_ledger.department_workspace_before_named_it(jsonb) FROM helpconnect_case_api;
CREATE FUNCTION case_ledger.department_workspace(p jsonb) RETURNS jsonb LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    board jsonb := case_ledger.department_workspace_before_named_it(p);
BEGIN
    IF board IS NULL OR p->>'role' IS DISTINCT FROM 'it' THEN RETURN board; END IF;
    RETURN (SELECT coalesce(jsonb_agg(CASE WHEN transfer.next_id IS NULL THEN item ELSE
        item || jsonb_build_object('named_assignment',jsonb_build_object(
            'assignee',assignment.person_ref,'name',staff.display_name,'previous_assignee',prior.person_ref,
            'actor',transfer.actor_ref,'reason',transfer.reason,'recorded_at',assignment.recorded_at,
            'handoffs',(SELECT count(*) FROM case_ledger.pilot_it_handovers h
                JOIN case_ledger.pilot_it_assignments a ON a.id=h.next_id
                WHERE a.case_id=assignment.case_id AND a.scope='task' AND a.sequence>coalesce((
                    SELECT max(ended.sequence) FROM case_ledger.pilot_it_assignments ended
                    WHERE ended.case_id=a.case_id AND ended.scope=a.scope AND ended.person_ref IS NULL
                      AND ended.sequence<assignment.sequence),0)))) END ORDER BY occurrence),'[]')
        FROM jsonb_array_elements(board) WITH ORDINALITY AS visible(item,occurrence)
        LEFT JOIN case_ledger.pilot_it_handover_targets assignment
            ON assignment.scope='task' AND assignment.case_id=(item->>'id')::uuid
        LEFT JOIN case_ledger.pilot_it_handovers transfer ON transfer.next_id=assignment.id
        LEFT JOIN case_ledger.pilot_it_assignments prior ON prior.id=transfer.previous_id
        LEFT JOIN case_ledger.pilot_it_staff staff ON staff.person_ref=assignment.person_ref);
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.department_workspace(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.department_workspace(jsonb) TO helpconnect_case_api;


-- Once a task has a named handover, the normal workflow checks the active
-- assignment on both read and append. Older duty clients cannot keep writing.
ALTER FUNCTION case_ledger.local_workflow_scope(jsonb) RENAME TO local_workflow_scope_before_named_it;
CREATE FUNCTION case_ledger.local_workflow_scope(p jsonb) RETURNS boolean LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    actor text := p->>'actor';
    action text := p#>>'{request,action}';
    allowed boolean := action IN ('start','complete','reject','wait','resume_task','escalate_task');
    named boolean := p ? 'named_assignment';
    case_ref uuid := (p->>'id')::uuid;
BEGIN
    IF p ? 'named_check' THEN
        PERFORM FROM case_ledger.cases WHERE id=case_ref FOR UPDATE;
        RETURN p->>'role' IS NOT DISTINCT FROM 'connector'
            AND actor IS NOT DISTINCT FROM 'synthetic-access-connector'
            AND action IS NOT DISTINCT FROM 'connector_result'
            AND EXISTS (SELECT FROM case_ledger.pending_named_it_checks q
                WHERE q.case_id=case_ref AND q.origin_version=(p#>>'{request,origin_version}')::bigint
                  AND q.correlation_id=(p->>'named_check')::uuid AND q.correlation_id=(p->>'correlation')::uuid);
    END IF;
    IF p->>'role'='it' AND p#>>'{request,department}'='it' THEN
        IF case_ref IS NULL AND allowed AND EXISTS (
            SELECT FROM case_ledger.pilot_it_staff WHERE person_ref=actor) THEN
            -- Verify a historical recorded actor independently of today's roster.
            RETURN true;
        END IF;
        IF case_ref IS NOT NULL AND (named OR action IS DISTINCT FROM 'workspace') THEN
            PERFORM FROM case_ledger.cases WHERE id=case_ref FOR UPDATE;
            IF named THEN
                RETURN (coalesce(allowed,false) OR action IS NOT DISTINCT FROM 'workspace')
                    AND p->>'department_workspace' IS NOT DISTINCT FROM '1'
                    AND p#>>'{request,named_assignment}' IS NOT DISTINCT FROM p->>'named_assignment'
                    AND EXISTS (SELECT FROM case_ledger.pilot_it_continuity c
                        WHERE c.id=(p->>'named_assignment')::uuid AND c.case_id=case_ref
                          AND c.scope='task' AND c.access='assignee' AND c.person_ref=actor)
                    AND EXISTS (SELECT FROM case_ledger.pilot_it_staff WHERE person_ref=actor AND enabled FOR SHARE);
            END IF;
            IF EXISTS (SELECT FROM case_ledger.pilot_it_continuity c
                WHERE c.case_id=case_ref AND c.scope='task' AND c.access='assignee') THEN
                RETURN false;
            END IF;
        END IF;
    END IF;
    IF named THEN RETURN false; END IF;
    RETURN case_ledger.local_workflow_scope_before_named_it(p);
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.local_workflow_scope(jsonb) FROM PUBLIC;

-- Replace only the case eligibility clause in the two current workflow
-- functions, keeping their replay, clock, version, audit and outbox logic.
ALTER FUNCTION case_ledger.read_workflow_without_service_clock(jsonb) RENAME TO read_workflow_before_named_it;
ALTER FUNCTION case_ledger.append_local_workflow(jsonb) RENAME TO append_workflow_before_named_it;
REVOKE ALL ON FUNCTION case_ledger.append_workflow_before_named_it(jsonb) FROM helpconnect_case_api;


CREATE FUNCTION case_ledger.read_workflow_without_service_clock(p jsonb) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    target case_ledger.cases%ROWTYPE;
    workflow case_ledger.local_workflows%ROWTYPE;
    actions jsonb;
    prior case_ledger.local_workflow_actions%ROWTYPE;
BEGIN
    IF NOT case_ledger.local_workflow_scope(p) THEN
        RETURN NULL;
    END IF;
    SELECT c.* INTO target FROM case_ledger.cases c
    JOIN case_ledger.local_workflows w ON w.case_id = c.id
    WHERE c.id = (p->>'id')::uuid AND (
        (c.data_classification = 'internal' AND c.osc_owner_ref = 'synthetic-osc-queue')
        OR (p ? 'named_assignment' AND c.data_classification = 'restricted'
            AND c.osc_owner_ref = 'synthetic-restricted-osc'))
        AND (p->>'role' <> 'requester' OR c.requester_ref = p->>'actor')
        AND (p #>> '{request,department}' IS NULL OR coalesce(
            (w.policy->'tasks') ? (p #>> '{request,department}'),
            p #>> '{request,department}' IN ('finance', 'registry', 'it')
        ))
    FOR SHARE OF c;
    IF NOT FOUND OR (p->>'role' = 'delegate'
        AND NOT case_ledger.can_verify_local_remedy(target.id, p->>'actor')) THEN
        RETURN NULL;
    END IF;
    IF p ? 'named_assignment' AND p#>>'{request,action}'='workspace'
        AND target.data_classification='restricted' THEN
        INSERT INTO case_ledger.audit(case_id,actor_ref,acting_role,requester_ref,source_system,correlation_id,
            previous_status,new_status,policy_version,reason,occurred_at)
        VALUES(target.id,p->>'actor','pilot-engineer',target.requester_ref,target.source_system,(p->>'correlation')::uuid,
            target.status,target.status,'local-named-it-handover-v1','restricted engineer workflow read',clock_timestamp());
        IF NOT FOUND THEN RAISE EXCEPTION 'Missing restricted engineer workflow audit'; END IF;
    END IF;
    SELECT * INTO prior FROM case_ledger.local_workflow_actions
    WHERE case_id = target.id AND actor_ref = p->>'actor' AND idempotency_key = p->>'key';
    IF FOUND THEN
        IF prior.request IS DISTINCT FROM p->'request' THEN
            RAISE EXCEPTION 'Workflow action key already used' USING ERRCODE = 'HC001';
        END IF;
        IF p ? 'named_assignment' THEN
            IF NOT case_ledger.named_it_task_receipt(p) THEN
                RAISE EXCEPTION 'Incomplete named IT task receipt';
            END IF;
        END IF;
        RETURN jsonb_build_object('replay', prior.response);
    END IF;
    SELECT * INTO STRICT workflow FROM case_ledger.local_workflows WHERE case_id = target.id;
    SELECT coalesce(jsonb_agg(to_jsonb(history) ORDER BY version), '[]')
    INTO actions FROM (
        SELECT a.version, a.occurred_at, a.request, a.outcome,
               jsonb_build_object(
                   'authorised', coalesce(case_ledger.local_workflow_scope(jsonb_build_object(
                       'actor', a.actor_ref, 'role', audit.acting_role, 'request', a.request
                   )), false)
                       AND (audit.acting_role <> 'requester' OR a.actor_ref = target.requester_ref),
                   'correlation', audit.correlation_id,
                   'retry_decision', audit.acting_role = 'supervisor'
                       AND a.actor_ref = 'synthetic-osc-supervisor'
                       AND a.request->>'action' = 'retry'
                       AND audit.reason = a.request->>'reason',
                   'connector_key', CASE WHEN audit.acting_role = 'connector' THEN a.idempotency_key END
               ) AS provenance,
               CASE WHEN audit.new_status IN ('CLOSED_RESOLVED', 'CLOSED_UNRESOLVED')
                         AND audit.previous_status <> audit.new_status
                         AND audit.acting_role = 'supervisor'
                         AND a.actor_ref = 'synthetic-osc-supervisor'
                         AND a.response->'version' = to_jsonb(a.version)
                    THEN jsonb_build_object('sla', a.response->'sla', 'tasks', a.response->'tasks')
               END AS frozen_response,
               CASE WHEN a.request->>'action' = 'complete'
                         AND a.actor_ref = 'synthetic-department-' || (a.request->>'department')
                         AND audit.acting_role = a.request->>'department'
                         AND a.response->'version' = to_jsonb(a.version)
                         AND a.response #>> '{task,status}' = 'completed'
                    THEN a.response->'task'
               END AS completed_task_response,
               CASE
                   WHEN outcome->'contract' = '2'::jsonb
                       AND a.actor_ref IN ('synthetic-osc-agent', 'synthetic-osc-supervisor')
                       THEN jsonb_build_object('version', response->'version', 'tasks', response->'tasks')
                   WHEN outcome->'contract' = '2'::jsonb AND request->>'action' = 'reject'
                       AND a.actor_ref = 'synthetic-department-' || (request->>'department')
                       THEN jsonb_build_object(
                           'version', response->'version',
                           'tasks', jsonb_build_object(request->>'department', response->'task')
                       )
               END AS assignment_response
        FROM case_ledger.local_workflow_actions a
        LEFT JOIN case_ledger.audit audit ON audit.case_id = a.case_id
            AND audit.previous_version = a.version - 1 AND audit.actor_ref = a.actor_ref
            AND audit.occurred_at = a.occurred_at
        WHERE a.case_id = target.id
        UNION ALL
        SELECT previous_version + 1, occurred_at,
               jsonb_build_object('action', 'transition', 'target', 'withdrawn', 'reason', 'withdrawal'),
               '{}'::jsonb, NULL::jsonb, NULL::jsonb, NULL::jsonb, NULL::jsonb
        FROM case_ledger.audit
        WHERE case_id = target.id AND new_status = 'WITHDRAWN' AND previous_status <> 'WITHDRAWN'
    ) history;
    RETURN jsonb_build_object(
        'id', target.id, 'version', target.version, 'owner', target.osc_owner_ref,
        'accepted_at', workflow.accepted_at, 'policy', workflow.policy, 'actions', actions,
        'as_of', clock_timestamp()
    );
END;
$$;

CREATE FUNCTION case_ledger.append_workflow_with_named_it(p jsonb) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    target case_ledger.cases%ROWTYPE;
    prior case_ledger.local_workflow_actions%ROWTYPE;
    command jsonb := p->'request';
    observation jsonb := p->'outcome';
    connector_action boolean := p->>'role' = 'connector';
    report_insert boolean := p->'report_insert' = 'true'::jsonb;
    origin case_ledger.local_workflow_actions%ROWTYPE;
    response_data jsonb := p->'response';
    new_status text := p->>'status';
    event_time timestamptz := (p->>'as_of')::timestamptz;
BEGIN
    IF NOT case_ledger.local_workflow_scope(p) THEN
        RETURN NULL;
    END IF;
    SELECT c.* INTO target FROM case_ledger.cases c
    JOIN case_ledger.local_workflows w ON w.case_id = c.id
    WHERE c.id = (p->>'id')::uuid AND (
        (c.data_classification = 'internal' AND c.osc_owner_ref = 'synthetic-osc-queue')
        OR ((p ? 'named_assignment' OR p ? 'named_check') AND c.data_classification = 'restricted'
            AND c.osc_owner_ref = 'synthetic-restricted-osc'))
        AND (p->>'role' <> 'requester' OR c.requester_ref = p->>'actor')
        AND (p #>> '{request,department}' IS NULL OR coalesce(
            (w.policy->'tasks') ? (p #>> '{request,department}'),
            p #>> '{request,department}' IN ('finance', 'registry', 'it')
        ))
    FOR UPDATE OF c;
    IF NOT FOUND OR (p->>'role' = 'delegate'
        AND NOT case_ledger.can_verify_local_remedy(target.id, p->>'actor')) THEN
        RETURN NULL;
    END IF;
    IF connector_action AND NOT p ? 'named_check' AND EXISTS (
        SELECT FROM case_ledger.named_it_checks q WHERE q.case_id=target.id
          AND q.origin_version=(command->>'origin_version')::bigint) THEN
        RETURN NULL;
    END IF;
    SELECT * INTO prior FROM case_ledger.local_workflow_actions
    WHERE case_id = target.id AND actor_ref = p->>'actor' AND idempotency_key = p->>'key';
    IF FOUND THEN
        IF prior.request IS DISTINCT FROM command OR (connector_action AND prior.outcome IS DISTINCT FROM observation) THEN
            RAISE EXCEPTION 'Workflow action key already used' USING ERRCODE = 'HC001';
        END IF;
        IF p ? 'named_assignment' AND NOT connector_action
            AND NOT case_ledger.named_it_task_receipt(p - ARRAY['outcome','response','status','correlation']) THEN
            RAISE EXCEPTION 'Incomplete named IT task receipt';
        END IF;
        IF report_insert THEN
            RETURN jsonb_build_object('inserted', false, 'response', prior.response);
        END IF;
        RETURN prior.response;
    END IF;
    IF connector_action THEN
        IF (observation->'contract' = '3'::jsonb
            AND jsonb_typeof(observation->'timed_out') = 'boolean'
            AND jsonb_typeof(observation->'unavailable') = 'boolean'
            AND NOT (observation->'timed_out' = 'true'::jsonb AND observation->'unavailable' = 'true'::jsonb)
            AND (observation->'fact' = 'null'::jsonb OR (
                observation->>'fact' IN ('fixture-a', 'fixture-b')
                AND observation->'timed_out' = 'false'::jsonb AND observation->'unavailable' = 'false'::jsonb
            ))
            AND observation->>'completed_at' ~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-5][0-9])$'
            AND pg_input_is_valid(observation->>'completed_at', 'timestamp with time zone')
            AND jsonb_typeof(command->'origin_version') = 'number'
            AND command->>'origin_version' ~ '^[1-9][0-9]*$'
            AND pg_input_is_valid(command->>'origin_version', 'bigint')
            AND p->>'key' = 'access-check-' || (command->>'origin_version')
            AND jsonb_typeof(command->'cycle') = 'number'
            AND command->>'cycle' ~ '^(0|[1-9][0-9]*)$'
            AND pg_input_is_valid(command->>'cycle', 'bigint')
            AND jsonb_typeof(command->'targets') = 'object'
            AND command->'targets' <> '{}'::jsonb
            AND command - ARRAY['action', 'origin_version', 'cycle', 'targets'] = '{}'::jsonb
            AND observation - ARRAY['contract', 'timed_out', 'unavailable', 'fact', 'completed_at'] = '{}'::jsonb
        ) IS NOT TRUE THEN
            RAISE EXCEPTION 'Incomplete connector observation' USING ERRCODE = 'HC006';
        END IF;

        event_time := clock_timestamp();
        IF (observation->>'completed_at')::timestamptz > event_time THEN
            RAISE EXCEPTION 'Connector completion is after append time' USING ERRCODE = 'HC006';
        END IF;

        SELECT * INTO origin FROM case_ledger.local_workflow_actions
        WHERE case_id = target.id AND version = (command->>'origin_version')::bigint
            AND request->>'action' IN ('complete', 'retry');
        IF NOT FOUND OR origin.outcome->'dispatch' IS DISTINCT FROM
            jsonb_build_object('cycle', command->'cycle', 'targets', command->'targets')
            OR (observation->>'completed_at')::timestamptz < origin.occurred_at THEN
            RAISE EXCEPTION 'Connector observation has no matching dispatch' USING ERRCODE = 'HC006';
        END IF;
        IF EXISTS (
            SELECT FROM jsonb_each(command->'targets') AS targets(department, facts)
            WHERE jsonb_typeof(facts) <> 'object'
                OR EXISTS (
                    SELECT FROM jsonb_each(CASE WHEN jsonb_typeof(facts) = 'object' THEN facts ELSE '{}' END)
                    WHERE value NOT IN ('"fixture-a"'::jsonb, '"fixture-b"'::jsonb)
                )
        ) THEN
            RAISE EXCEPTION 'Invalid connector targets' USING ERRCODE = 'HC006';
        END IF;
        new_status := target.status;
        response_data := '{}'::jsonb;
    ELSIF command->>'action' = 'connector_result' OR (p ? 'named_assignment' AND command->>'action'='workspace') THEN
        RAISE EXCEPTION 'Ineligible connector observation' USING ERRCODE = 'HC006';
    ELSIF target.version IS DISTINCT FROM (command->>'expected_version')::bigint THEN
        RAISE EXCEPTION 'Case version changed' USING ERRCODE = 'HC005';
    END IF;
    IF (command->>'action' <> 'transition' AND new_status IS DISTINCT FROM target.status)
        OR (new_status = 'WITHDRAWN' AND NOT connector_action)
        OR (new_status IN ('CLOSED_RESOLVED', 'CLOSED_UNRESOLVED', 'REOPENED')
            AND new_status IS DISTINCT FROM target.status AND p->>'role' <> 'supervisor') THEN
        RAISE EXCEPTION 'Ineligible workflow action' USING ERRCODE = 'HC006';
    END IF;

    IF observation ? 'dispatch' AND EXISTS (
        SELECT FROM case_ledger.pending_named_it_checks q
        JOIN case_ledger.local_workflow_actions queued ON queued.case_id=q.case_id AND queued.version=q.origin_version
        CROSS JOIN LATERAL jsonb_object_keys(observation#>'{dispatch,targets}') AS target_department(name)
        WHERE q.case_id=target.id AND queued.outcome#>'{dispatch,cycle}'=observation#>'{dispatch,cycle}'
          AND (queued.outcome#>'{dispatch,targets}') ? target_department.name) THEN
        RAISE EXCEPTION 'A dependent check for this task is already pending' USING ERRCODE='HC006';
    END IF;

    UPDATE case_ledger.cases
    SET status = new_status, version = version + 1 WHERE id = target.id;
    IF (p ? 'named_assignment' OR p ? 'named_check') AND NOT FOUND THEN
        RAISE EXCEPTION 'Missing named IT case version advance';
    END IF;
    INSERT INTO case_ledger.local_workflow_actions
        (case_id, version, actor_ref, idempotency_key, request, outcome, response, occurred_at)
    VALUES (target.id, target.version + 1, p->>'actor', p->>'key',
            command, observation, response_data, event_time);
    INSERT INTO case_ledger.audit
        (case_id, actor_ref, acting_role, source_system, correlation_id, previous_status,
         new_status, policy_version, reason, occurred_at, previous_version)
    VALUES (target.id, p->>'actor', p->>'role', target.source_system, (p->>'correlation')::uuid,
            target.status, new_status,
            CASE WHEN p #>> '{request,department}' IS NULL THEN 'T005-SLA-LOCAL-v1' ELSE 'T005-OLA-LOCAL-v1' END,
            coalesce(p #>> '{request,reason}', p #>> '{request,action}'), event_time, target.version);
    INSERT INTO case_ledger.outbox
        (subject_ref, event_type, schema_version, source_system, correlation_id, data_classification,
         payload, occurred_at)
    VALUES (target.id, 'case.workflow_updated', '1.0', target.source_system, (p->>'correlation')::uuid,
            target.data_classification, jsonb_build_object('version', target.version + 1), event_time);
    IF p ? 'named_assignment' AND observation ? 'dispatch' THEN
        INSERT INTO case_ledger.named_it_checks
            (case_id,origin_version,correlation_id,requester_ref,data_classification,created_at)
        VALUES(target.id,target.version+1,(p->>'correlation')::uuid,
            target.requester_ref,target.data_classification,event_time);
    END IF;
    IF (p ? 'named_assignment' OR p ? 'named_check') AND NOT case_ledger.named_it_task_receipt(
        p || jsonb_build_object('response',response_data,'status',new_status)) THEN
        RAISE EXCEPTION 'Incomplete named IT workflow receipt';
    END IF;
    IF report_insert THEN
        RETURN jsonb_build_object('inserted', true, 'response', response_data);
    END IF;
    RETURN response_data;
END;
$$;
-- The HTTP writer cannot run observations. The worker derives every scope
-- field and the original correlation from the committed obligation.
CREATE FUNCTION case_ledger.append_local_workflow(p jsonb) RETURNS jsonb
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT CASE WHEN NOT p ? 'named_check'
        THEN case_ledger.append_workflow_with_named_it(p) END
$$;

CREATE FUNCTION case_ledger.run_named_it_check(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    pending case_ledger.named_it_checks%ROWTYPE;
    origin case_ledger.local_workflow_actions%ROWTYPE;
    fixture_outcome text := p->>'outcome';
    result jsonb;
BEGIN
    IF fixture_outcome IS NULL OR fixture_outcome NOT IN ('fixture-a','fixture-b') THEN
        RAISE EXCEPTION 'Unknown synthetic check outcome' USING ERRCODE='22023';
    END IF;
    SELECT q.* INTO pending FROM case_ledger.pending_named_it_checks q
    JOIN case_ledger.cases c ON c.id=q.case_id
    ORDER BY q.created_at,q.correlation_id LIMIT 1 FOR UPDATE OF c SKIP LOCKED;
    IF NOT FOUND THEN RETURN '{"state":"idle"}'::jsonb; END IF;

    -- Recheck after acquiring the case lock, including after another worker's
    -- commit between the selection snapshot and lock acquisition.
    IF NOT EXISTS (SELECT FROM case_ledger.pending_named_it_checks q
        WHERE q.correlation_id=pending.correlation_id) THEN RETURN '{"state":"idle"}'::jsonb; END IF;

    SELECT * INTO STRICT origin FROM case_ledger.local_workflow_actions
        WHERE case_id=pending.case_id AND version=pending.origin_version;
    result := case_ledger.append_workflow_with_named_it(jsonb_build_object(
        'id',pending.case_id,'actor','synthetic-access-connector','role','connector',
        'department_workspace','1','named_check',pending.correlation_id,'correlation',pending.correlation_id,
        'key','access-check-' || origin.version,'report_insert',true,
        'request',jsonb_build_object('action','connector_result','origin_version',origin.version) || (origin.outcome->'dispatch'),
        'outcome',jsonb_build_object('contract',3,'completed_at',clock_timestamp(),
            'timed_out',false,'unavailable',false,'fact',fixture_outcome)));
    IF result->'inserted' IS DISTINCT FROM 'true'::jsonb THEN
        RAISE EXCEPTION 'Missing committed dependent check';
    END IF;
    UPDATE case_ledger.named_it_checks q SET completed_version=c.version
        FROM case_ledger.cases c
        WHERE q.correlation_id=pending.correlation_id AND q.completed_version IS NULL AND c.id=q.case_id;
    IF NOT FOUND OR NOT EXISTS (
        SELECT FROM case_ledger.named_it_checks q
        JOIN case_ledger.local_workflow_actions w ON w.case_id=q.case_id AND w.version=q.completed_version
        WHERE q.correlation_id=pending.correlation_id AND w.idempotency_key='access-check-' || origin.version) THEN
        RAISE EXCEPTION 'Missing dependent check completion';
    END IF;
    RETURN '{"state":"completed"}'::jsonb;
END;
$$;

DO $$ BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname='helpconnect_named_check_worker') THEN
        CREATE ROLE helpconnect_named_check_worker NOLOGIN;
    END IF;
END $$;
GRANT USAGE ON SCHEMA case_ledger TO helpconnect_named_check_worker;
REVOKE ALL ON FUNCTION case_ledger.run_named_it_check(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.run_named_it_check(jsonb) TO helpconnect_named_check_worker;


REVOKE ALL ON FUNCTION case_ledger.append_workflow_with_named_it(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION case_ledger.read_workflow_without_service_clock(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION case_ledger.append_local_workflow(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.append_local_workflow(jsonb) TO helpconnect_case_api;
COMMIT;
