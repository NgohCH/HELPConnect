BEGIN;

CREATE INDEX case_acceptance_events_by_subject ON case_ledger.outbox (subject_ref);
CREATE INDEX case_acceptance_audits_by_case ON case_ledger.audit (case_id)
    WHERE reason = 'case accepted';

-- Scope by case: separate intake requests may legitimately share a correlation.
-- On replay, later case changes and their outbox events must remain independent.
CREATE FUNCTION case_ledger.has_acceptance_receipt(target uuid) RETURNS boolean
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT count(*) = 1 AND coalesce(bool_and(
        a.actor_ref = c.accepted_by AND a.source_system = c.source_system
        AND a.previous_status IS NULL AND a.new_status = 'NEW'
        AND e.event_type = 'case.accepted' AND e.schema_version = '1.0'
        AND e.correlation_id = a.correlation_id AND e.occurred_at = a.occurred_at
        AND e.source_system = c.source_system AND e.data_classification = c.data_classification
        AND e.payload = '{}'::jsonb
    ), false)
    FROM case_ledger.cases c
    JOIN case_ledger.audit a ON a.case_id = c.id AND a.reason = 'case accepted'
    JOIN case_ledger.outbox e ON e.subject_ref = c.id AND e.event_type = 'case.accepted'
    WHERE c.id = target;
$$;
REVOKE ALL ON FUNCTION case_ledger.has_acceptance_receipt(uuid) FROM PUBLIC;

CREATE OR REPLACE FUNCTION case_ledger.accept_case(
    p_actor_ref text,
    p_acting_role text,
    p_requester_ref text,
    p_source_system text,
    p_source_context text,
    p_idempotency_key text,
    p_submission jsonb,
    p_route_ref text,
    p_data_classification text,
    p_correlation_id uuid
) RETURNS uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    accepted_case_id uuid;
    accepted_at timestamptz := statement_timestamp();
    original_submission jsonb;
    osc_owner text;
    route_policy_version text;
BEGIN
    IF EXISTS (
        SELECT 1
        FROM unnest(ARRAY[
            p_actor_ref, p_acting_role, p_requester_ref, p_source_system,
            p_source_context, p_idempotency_key, p_route_ref
        ]) AS required(value)
        WHERE value IS NULL OR value !~ '[^[:space:]]'
    )
        OR octet_length(p_actor_ref) > 200
        OR octet_length(p_requester_ref) > 200
        OR octet_length(p_source_system) > 100
        OR octet_length(p_source_context) > 200
        OR octet_length(p_idempotency_key) > 200
        OR p_correlation_id IS NULL
        OR jsonb_typeof(p_submission -> 'text') IS DISTINCT FROM 'string'
        OR p_submission ->> 'text' !~ '[^[:space:]]'
    THEN
        RAISE EXCEPTION 'Invalid case acceptance inputs' USING ERRCODE = '22023';
    END IF;

    -- Serialize by scope before replay lookup and route resolution. Hash
    -- collisions only make callers wait. The unique constraint enforces identity.
    PERFORM pg_advisory_xact_lock(hashtextextended(jsonb_build_array(
        p_actor_ref, p_requester_ref, p_source_system, p_source_context,
        p_route_ref, p_data_classification, p_idempotency_key
    )::text, 0));

    SELECT id, submission INTO accepted_case_id, original_submission
    FROM case_ledger.cases
    WHERE accepted_by = p_actor_ref
      AND requester_ref = p_requester_ref
      AND source_system = p_source_system
      AND source_context = p_source_context
      AND route_ref = p_route_ref
      AND data_classification = p_data_classification
      AND idempotency_key = p_idempotency_key;

    IF FOUND THEN
        IF original_submission IS DISTINCT FROM p_submission THEN
            RAISE EXCEPTION 'Idempotency key already used for a different submission'
                USING ERRCODE = 'HC001';
        END IF;
        IF NOT case_ledger.has_acceptance_receipt(accepted_case_id) THEN
            RAISE EXCEPTION 'Incomplete case acceptance receipt';
        END IF;
        RETURN accepted_case_id;
    END IF;

    SELECT route.osc_owner_ref, route.policy_version
    INTO osc_owner, route_policy_version
    FROM case_ledger.intake_routes route
    WHERE route.source_system = p_source_system
      AND route.route_ref = p_route_ref
      AND route.data_classification = p_data_classification
      AND route.enabled
    FOR SHARE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'No eligible OSC intake route' USING ERRCODE = 'HC002';
    END IF;

    INSERT INTO case_ledger.cases (
        accepted_by, requester_ref, source_system, source_context, idempotency_key,
        route_ref, submission, osc_owner_ref, data_classification
    ) VALUES (
        p_actor_ref, p_requester_ref, p_source_system, p_source_context, p_idempotency_key,
        p_route_ref, p_submission, osc_owner, p_data_classification
    )
    RETURNING id INTO accepted_case_id;

    INSERT INTO case_ledger.audit (
        case_id, actor_ref, acting_role, source_system, correlation_id,
        new_status, policy_version, reason, occurred_at
    ) VALUES (
        accepted_case_id, p_actor_ref, p_acting_role, p_source_system, p_correlation_id,
        'NEW', route_policy_version, 'case accepted', accepted_at
    );

    INSERT INTO case_ledger.outbox (
        subject_ref, event_type, schema_version, source_system, correlation_id,
        data_classification, payload, occurred_at
    ) VALUES (
        accepted_case_id, 'case.accepted', '1.0', p_source_system, p_correlation_id,
        p_data_classification, '{}'::jsonb, accepted_at
    );

    IF NOT case_ledger.has_acceptance_receipt(accepted_case_id) THEN
        RAISE EXCEPTION 'Incomplete case acceptance receipt';
    END IF;
    RETURN accepted_case_id;
END;
$$;

COMMIT;
