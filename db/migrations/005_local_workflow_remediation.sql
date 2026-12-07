BEGIN;

CREATE TABLE case_ledger.remedy_delegations (
    case_id uuid NOT NULL REFERENCES case_ledger.local_workflows (case_id),
    actor_ref text NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    PRIMARY KEY (case_id, actor_ref)
);

CREATE FUNCTION case_ledger.can_verify_local_remedy(case_ref uuid, actor text) RETURNS boolean
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    expiry timestamptz;
BEGIN
    SELECT expires_at INTO expiry FROM case_ledger.remedy_delegations
    WHERE case_id = case_ref AND actor_ref = actor AND revoked_at IS NULL FOR SHARE;
    RETURN coalesce(expiry > clock_timestamp(), false);
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.can_verify_local_remedy(uuid, text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION case_ledger.local_workflow_scope(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT coalesce(
        (p->>'actor' = 'synthetic-osc-agent' AND p->>'role' = 'agent')
        OR (p->>'actor' = 'synthetic-osc-supervisor' AND p->>'role' = 'supervisor')
        OR (p->>'actor' = 'synthetic-access-connector' AND p->>'role' = 'connector'
            AND p #>> '{request,action}' = 'connector_result')
        OR (p->>'role' = 'requester' AND p #>> '{request,action}' IN ('confirm', 'dispute'))
        OR (p->>'actor' = 'synthetic-staff-delegate' AND p->>'role' = 'delegate'
            AND p #>> '{request,action}' IN ('confirm', 'dispute'))
        OR (p->>'role' ~ '^[a-z][a-z0-9-]{0,31}$'
            AND p->>'actor' = 'synthetic-department-' || (p->>'role')
            AND p #>> '{request,department}' = p->>'role'
            AND p #>> '{request,action}' IN ('start', 'complete', 'reject')),
        false
    );
$$;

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
    SELECT coalesce(jsonb_agg(jsonb_build_array(occurred_at, request, outcome) ORDER BY version), '[]')
    INTO actions FROM (
        SELECT version, occurred_at, request, outcome FROM case_ledger.local_workflow_actions
        WHERE case_id = target.id
        UNION ALL
        SELECT previous_version + 1, occurred_at,
               jsonb_build_object('action', 'transition', 'target', 'withdrawn', 'reason', 'withdrawal'),
               '{}'::jsonb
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

CREATE OR REPLACE FUNCTION case_ledger.append_local_workflow(p jsonb) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    target case_ledger.cases%ROWTYPE;
    prior case_ledger.local_workflow_actions%ROWTYPE;
    new_status text := p->>'status';
    event_time timestamptz := (p->>'as_of')::timestamptz;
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
    FOR UPDATE OF c;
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
        RETURN prior.response;
    END IF;
    IF target.version IS DISTINCT FROM (p #>> '{request,expected_version}')::bigint THEN
        RAISE EXCEPTION 'Case version changed' USING ERRCODE = 'HC005';
    END IF;
    IF (p #>> '{request,action}' <> 'transition' AND new_status IS DISTINCT FROM target.status)
        OR new_status IS NOT DISTINCT FROM 'WITHDRAWN'
        OR (new_status IN ('CLOSED_RESOLVED', 'CLOSED_UNRESOLVED', 'REOPENED')
            AND new_status IS DISTINCT FROM target.status AND p->>'role' <> 'supervisor') THEN
        RAISE EXCEPTION 'Ineligible workflow action' USING ERRCODE = 'HC006';
    END IF;

    UPDATE case_ledger.cases
    SET status = new_status, version = version + 1 WHERE id = target.id;
    INSERT INTO case_ledger.local_workflow_actions
        (case_id, version, actor_ref, idempotency_key, request, outcome, response, occurred_at)
    VALUES (target.id, target.version + 1, p->>'actor', p->>'key',
            p->'request', p->'outcome', p->'response', event_time);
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
    RETURN p->'response';
END;
$$;

COMMIT;
