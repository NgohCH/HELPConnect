BEGIN;

-- Include committed dispatch provenance and frozen terminal projections in internal replay.
CREATE OR REPLACE FUNCTION case_ledger.read_local_workflow(p jsonb) RETURNS jsonb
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
    WHERE c.id = (p->>'id')::uuid AND c.data_classification = 'internal'
        AND c.osc_owner_ref = 'synthetic-osc-queue'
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
    SELECT * INTO prior FROM case_ledger.local_workflow_actions
    WHERE case_id = target.id AND actor_ref = p->>'actor' AND idempotency_key = p->>'key';
    IF FOUND THEN
        IF prior.request IS DISTINCT FROM p->'request' THEN
            RAISE EXCEPTION 'Workflow action key already used' USING ERRCODE = 'HC001';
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

COMMIT;
