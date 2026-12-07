BEGIN;
ALTER TABLE case_ledger.case_assignments ADD COLUMN inherited_due boolean NOT NULL DEFAULT false;

CREATE OR REPLACE FUNCTION case_ledger.agent_assignment(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    target case_ledger.cases%ROWTYPE;
    current_assignment case_ledger.case_assignments%ROWTYPE;
    saved case_ledger.case_assignments%ROWTYPE;
    expected bigint := (p->>'expected_sequence')::bigint;
    roster jsonb;
    carry_deadline boolean;
    manager boolean := (p->>'role',p->>'actor',p->>'queue') IS NOT DISTINCT FROM
        ('supervisor','synthetic-osc-supervisor','synthetic-osc-queue');
    scope jsonb := CASE WHEN manager THEN p || '{"role":"agent"}'::jsonb ELSE p END;
BEGIN
    IF NOT manager AND NOT EXISTS (SELECT FROM case_ledger.osc_queue_agents
        WHERE queue_ref=p->>'queue' AND agent_ref=p->>'actor') THEN RETURN NULL; END IF;
    SELECT * INTO target FROM case_ledger.cases c WHERE c.id=(p->>'id')::uuid
        AND EXISTS (SELECT FROM case_ledger.intake_osc_cases(scope) permitted WHERE permitted.id=c.id)
        FOR UPDATE;
    IF NOT FOUND OR NOT EXISTS (SELECT FROM case_ledger.intake_osc_cases(scope) WHERE id=target.id) THEN RETURN NULL; END IF;
    IF target.data_classification='restricted' THEN
        INSERT INTO case_ledger.audit(case_id,actor_ref,acting_role,source_system,correlation_id,
            previous_status,new_status,policy_version,reason,occurred_at)
        VALUES(target.id,p->>'actor',p->>'role',target.source_system,(p->>'correlation')::uuid,
            target.status,target.status,'local-agent-v1','restricted assignment read',statement_timestamp());
        IF NOT FOUND THEN RAISE EXCEPTION 'Incomplete assignment access audit'; END IF;
    END IF;
    SELECT * INTO current_assignment FROM case_ledger.case_assignments WHERE case_id=target.id AND queue_ref=p->>'queue' ORDER BY sequence DESC LIMIT 1;
    IF p->>'key' IS NULL THEN
        IF manager AND target.status IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN') THEN RETURN NULL; END IF;
        SELECT jsonb_object_agg(agent_ref,display_name) INTO roster FROM case_ledger.osc_queue_agents WHERE queue_ref=p->>'queue';
        RETURN jsonb_build_object('id',target.id,'sequence',coalesce(current_assignment.sequence,0)::text,
            'assignee',current_assignment.assignee_ref,'context',current_assignment.context,
            'due_at',current_assignment.due_at,'agents',roster,'actor',current_assignment.actor_ref,
            'assigned_at',current_assignment.recorded_at,'previous_assignee',(
                SELECT assignee_ref FROM case_ledger.case_assignments
                WHERE case_id=target.id AND queue_ref=p->>'queue' AND sequence=current_assignment.expected_sequence));
    END IF;
    SELECT * INTO saved FROM case_ledger.case_assignments
        WHERE case_id=target.id AND queue_ref=p->>'queue' AND actor_ref=p->>'actor' AND command_key=p->>'key';
    IF FOUND THEN
        IF (saved.inherited_due AND p ? 'due_at') OR
            (saved.assignee_ref,saved.context,saved.expected_sequence,
                CASE WHEN NOT saved.inherited_due THEN saved.due_at END)
            IS DISTINCT FROM (p->>'assignee',p->>'context',expected,(p->>'due_at')::timestamptz) THEN
            RAISE EXCEPTION 'Conflicting handoff retry' USING ERRCODE='HC001';
        END IF;
    ELSE
        IF manager AND target.status IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN') THEN RETURN NULL; END IF;
        IF p->>'assignee' IS NOT NULL AND NOT EXISTS (SELECT FROM case_ledger.osc_queue_agents
            WHERE queue_ref=p->>'queue' AND agent_ref=p->>'assignee') THEN
            RAISE EXCEPTION 'Recipient outside queue' USING ERRCODE='HC003';
        END IF;
        IF expected IS DISTINCT FROM coalesce(current_assignment.sequence,0)
            OR current_assignment.assignee_ref IS NOT DISTINCT FROM p->>'assignee' THEN
            RAISE EXCEPTION 'Assignment changed' USING ERRCODE='HC005';
        END IF;
        carry_deadline := p->>'assignee' IS NOT NULL AND NOT (p ? 'due_at') AND current_assignment.due_at IS NOT NULL;
        INSERT INTO case_ledger.case_assignments(case_id, queue_ref, actor_ref, assignee_ref, command_key,
            expected_sequence, context, due_at, inherited_due, correlation_id)
        VALUES(target.id,p->>'queue',p->>'actor',p->>'assignee',p->>'key',expected,p->>'context',
            CASE WHEN carry_deadline THEN current_assignment.due_at ELSE (p->>'due_at')::timestamptz END,
            carry_deadline,(p->>'correlation')::uuid)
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

COMMIT;
