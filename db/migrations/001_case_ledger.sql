BEGIN;

CREATE SCHEMA case_ledger;

CREATE TABLE case_ledger.intake_routes (
    source_system text NOT NULL,
    route_ref text NOT NULL,
    data_classification text NOT NULL CHECK (data_classification IN ('internal', 'restricted')),
    osc_owner_ref text NOT NULL CHECK (osc_owner_ref ~ '[^[:space:]]'),
    policy_version text NOT NULL CHECK (policy_version ~ '[^[:space:]]'),
    enabled boolean NOT NULL DEFAULT false,
    PRIMARY KEY (source_system, route_ref, data_classification)
);

CREATE TABLE case_ledger.cases (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    accepted_by text NOT NULL CHECK (octet_length(accepted_by) BETWEEN 1 AND 200),
    requester_ref text NOT NULL CHECK (octet_length(requester_ref) BETWEEN 1 AND 200),
    source_system text NOT NULL CHECK (octet_length(source_system) BETWEEN 1 AND 100),
    source_context text NOT NULL CHECK (octet_length(source_context) BETWEEN 1 AND 200),
    idempotency_key text NOT NULL CHECK (octet_length(idempotency_key) BETWEEN 1 AND 200),
    route_ref text NOT NULL CHECK (route_ref ~ '[^[:space:]]'),
    submission jsonb NOT NULL,
    status text NOT NULL DEFAULT 'NEW',
    osc_owner_ref text NOT NULL CHECK (osc_owner_ref ~ '[^[:space:]]'),
    data_classification text NOT NULL CHECK (data_classification IN ('internal', 'restricted')),
    CONSTRAINT case_acceptance_key
        UNIQUE (accepted_by, requester_ref, source_system, source_context,
            route_ref, data_classification, idempotency_key)
);

CREATE TABLE case_ledger.audit (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    case_id uuid NOT NULL REFERENCES case_ledger.cases (id),
    actor_ref text NOT NULL,
    acting_role text NOT NULL,
    source_system text NOT NULL,
    correlation_id uuid NOT NULL,
    previous_status text,
    new_status text NOT NULL,
    policy_version text NOT NULL,
    reason text NOT NULL,
    occurred_at timestamptz NOT NULL
);

CREATE FUNCTION case_ledger.reject_audit_change() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    RAISE EXCEPTION 'Case audit records are append-only' USING ERRCODE = '55000';
END;
$$;

REVOKE ALL ON FUNCTION case_ledger.reject_audit_change() FROM PUBLIC;
CREATE TRIGGER audit_append_only
BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.audit
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE TABLE case_ledger.outbox (
    event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    subject_ref uuid NOT NULL REFERENCES case_ledger.cases (id),
    event_type text NOT NULL,
    schema_version text NOT NULL,
    source_system text NOT NULL,
    correlation_id uuid NOT NULL,
    data_classification text NOT NULL,
    payload jsonb NOT NULL,
    occurred_at timestamptz NOT NULL
);

-- Internal command. The caller supplies only a verified principal, validated
-- submission, classification and route reference. Acknowledge only after commit.
CREATE FUNCTION case_ledger.accept_case(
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

    RETURN accepted_case_id;
END;
$$;

REVOKE ALL ON FUNCTION case_ledger.accept_case(
    text, text, text, text, text, text, jsonb, text, text, uuid
) FROM PUBLIC;

COMMIT;
