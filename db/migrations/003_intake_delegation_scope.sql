BEGIN;

-- A legacy grant records no original source or classification.
ALTER TABLE case_ledger.delegations
    ADD COLUMN source_system text,
    ADD COLUMN data_classification text,
    DROP CONSTRAINT delegations_pkey,
    ADD CONSTRAINT delegations_scope_complete CHECK (
        (source_system IS NULL) = (data_classification IS NULL)
    ),
    ADD CONSTRAINT delegations_route_fkey
        FOREIGN KEY (source_system, route_ref, data_classification)
        REFERENCES case_ledger.intake_routes (source_system, route_ref, data_classification),
    ADD CONSTRAINT delegations_scope_key
        UNIQUE NULLS NOT DISTINCT (actor_ref, requester_ref, source_system, route_ref, data_classification);

CREATE OR REPLACE FUNCTION case_ledger.submit_case(p jsonb) RETURNS uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    intake_source CONSTANT text := 'help-connect';
    delegation_expiry timestamptz;
    accepted_id uuid;
BEGIN
    IF p->>'role' = 'delegate' THEN
        SELECT expires_at INTO delegation_expiry FROM case_ledger.delegations
        WHERE actor_ref = p->>'actor' AND requester_ref = p->>'requester'
            AND source_system = intake_source AND route_ref = p->>'route'
            AND data_classification = p->>'classification'
            AND revoked_at IS NULL AND expires_at > clock_timestamp()
        FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Delegation required' USING ERRCODE = 'HC003';
        END IF;
    ELSIF p->>'role' IS DISTINCT FROM 'requester' OR p->>'requester' IS DISTINCT FROM p->>'actor' THEN
        RAISE EXCEPTION 'Requester scope required' USING ERRCODE = 'HC003';
    END IF;

    BEGIN
        accepted_id := case_ledger.accept_case(
            p->>'actor', p->>'role', p->>'requester', intake_source, 'synthetic-intake',
            p->>'key', p->'submission', p->>'route', p->>'classification', (p->>'correlation')::uuid
        );
    EXCEPTION WHEN SQLSTATE 'HC001' OR SQLSTATE 'HC002' THEN
        IF delegation_expiry <= clock_timestamp() THEN
            RAISE EXCEPTION 'Delegation expired' USING ERRCODE = 'HC003';
        END IF;
        RAISE;
    END;
    IF delegation_expiry <= clock_timestamp() THEN
        RAISE EXCEPTION 'Delegation expired' USING ERRCODE = 'HC003';
    END IF;
    RETURN accepted_id;
END;
$$;

COMMIT;
