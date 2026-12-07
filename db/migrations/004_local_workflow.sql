BEGIN;

CREATE TABLE case_ledger.local_workflows (
    case_id uuid PRIMARY KEY REFERENCES case_ledger.cases (id),
    accepted_at timestamptz NOT NULL,
    policy jsonb NOT NULL
);

CREATE TABLE case_ledger.local_workflow_actions (
    case_id uuid NOT NULL REFERENCES case_ledger.local_workflows (case_id),
    version bigint NOT NULL,
    actor_ref text NOT NULL,
    idempotency_key text NOT NULL,
    request jsonb NOT NULL,
    outcome jsonb NOT NULL,
    response jsonb NOT NULL,
    occurred_at timestamptz NOT NULL,
    PRIMARY KEY (case_id, version),
    UNIQUE (case_id, actor_ref, idempotency_key)
);

CREATE TRIGGER local_workflow_actions_append_only
BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.local_workflow_actions
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE FUNCTION case_ledger.submit_local_workflow(p jsonb) RETURNS uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    accepted uuid;
BEGIN
    IF p #>> '{submission,category}' IS DISTINCT FROM 'moodle-access'
        OR p->>'classification' IS DISTINCT FROM 'internal'
        OR p->>'route' IS DISTINCT FROM 'synthetic-route'
        OR jsonb_typeof(p->'policy') IS DISTINCT FROM 'object' THEN
        RAISE EXCEPTION 'Invalid local workflow intake' USING ERRCODE = '22023';
    END IF;
    accepted := case_ledger.submit_case(p);
    IF NOT EXISTS (
        SELECT FROM case_ledger.cases
        WHERE id = accepted AND osc_owner_ref = 'synthetic-osc-queue'
    ) THEN
        RAISE EXCEPTION 'No eligible local workflow owner' USING ERRCODE = 'HC002';
    END IF;
    INSERT INTO case_ledger.local_workflows (case_id, accepted_at, policy)
    SELECT subject_ref, occurred_at, p->'policy' FROM case_ledger.outbox
    WHERE subject_ref = accepted AND event_type = 'case.accepted'
    ON CONFLICT (case_id) DO NOTHING;
    IF NOT EXISTS (SELECT FROM case_ledger.local_workflows WHERE case_id = accepted) THEN
        RAISE EXCEPTION 'Missing durable workflow acceptance' USING ERRCODE = '55000';
    END IF;
    RETURN accepted;
END;
$$;

-- Only the verified synthetic principals are passed here by the loopback adapter.
CREATE FUNCTION case_ledger.local_workflow_scope(p jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT coalesce(
        (p->>'actor' = 'synthetic-osc-agent' AND p->>'role' = 'agent')
        OR (p->>'actor' = 'synthetic-osc-supervisor' AND p->>'role' = 'supervisor')
        OR (p->>'role' = 'requester' AND p #>> '{request,action}' = 'confirm')
        OR (p->>'role' IN ('finance', 'registry', 'it')
            AND p->>'actor' = 'synthetic-department-' || (p->>'role')
            AND p #>> '{request,department}' = p->>'role'
            AND p #>> '{request,action}' IN ('start', 'complete', 'reject')),
        false
    );
$$;

CREATE FUNCTION case_ledger.read_local_workflow(p jsonb) RETURNS jsonb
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
    FOR SHARE OF c;
    IF NOT FOUND THEN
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

CREATE FUNCTION case_ledger.append_local_workflow(p jsonb) RETURNS jsonb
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
    FOR UPDATE OF c;
    IF NOT FOUND THEN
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

REVOKE ALL ON FUNCTION case_ledger.submit_local_workflow(jsonb), case_ledger.local_workflow_scope(jsonb),
    case_ledger.read_local_workflow(jsonb), case_ledger.append_local_workflow(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.submit_local_workflow(jsonb), case_ledger.read_local_workflow(jsonb),
    case_ledger.append_local_workflow(jsonb) TO helpconnect_case_api;

COMMIT;
