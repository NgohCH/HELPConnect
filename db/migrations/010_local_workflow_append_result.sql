BEGIN;

-- Report insert ownership from the same locked append that records the response.
CREATE OR REPLACE FUNCTION case_ledger.append_local_workflow(p jsonb) RETURNS jsonb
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
        IF prior.request IS DISTINCT FROM command
            OR (connector_action AND prior.outcome IS DISTINCT FROM observation) THEN
            RAISE EXCEPTION 'Workflow action key already used' USING ERRCODE = 'HC001';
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
    ELSIF command->>'action' = 'connector_result' THEN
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

    UPDATE case_ledger.cases
    SET status = new_status, version = version + 1 WHERE id = target.id;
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
    IF report_insert THEN
        RETURN jsonb_build_object('inserted', true, 'response', response_data);
    END IF;
    RETURN response_data;
END;
$$;

COMMIT;
