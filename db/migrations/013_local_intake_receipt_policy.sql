BEGIN;

CREATE OR REPLACE FUNCTION case_ledger.find_intake_receipt(p jsonb) RETURNS case_ledger.cases
LANGUAGE sql STABLE
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT c.* FROM case_ledger.cases c
    WHERE p->>'role' = 'requester'
        AND c.requester_ref = p->>'actor' AND c.accepted_by = c.requester_ref
        AND c.source_system = 'help-connect' AND c.source_context = 'synthetic-intake'
        AND c.idempotency_key = p->>'key' AND c.submission ? 'answers'
        AND (c.route_ref, c.data_classification) IN (
            ('synthetic-route', 'internal'), ('synthetic-restricted-route', 'restricted')
        )
    -- Submission supplies a route. Prefer its existing receipt if a legacy
    -- key was accepted twice. Route-neutral recovery still finds the earliest.
    ORDER BY ((c.route_ref, c.data_classification) IS NOT DISTINCT FROM
              (p->>'route', p->>'classification')) DESC,
             (SELECT min(a.occurred_at) FROM case_ledger.audit a
              WHERE a.case_id = c.id AND a.reason = 'case accepted'), c.id
    LIMIT 1;
$$;

CREATE OR REPLACE FUNCTION case_ledger.resolve_intake_attempt(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    accepted case_ledger.cases%ROWTYPE;
BEGIN
    IF p->>'role' IS DISTINCT FROM 'requester' THEN
        RAISE EXCEPTION 'Requester scope required' USING ERRCODE = 'HC003';
    END IF;
    IF (p->>'retire')::boolean THEN
        PERFORM case_ledger.intake_attempt_lock(p);
    END IF;
    accepted := case_ledger.find_intake_receipt(p);
    IF accepted.id IS NOT NULL THEN
        IF accepted.data_classification = 'restricted' THEN
            INSERT INTO case_ledger.audit (case_id, actor_ref, acting_role, source_system, correlation_id,
                previous_status, new_status, policy_version, reason, occurred_at)
            VALUES (accepted.id, p->>'actor', p->>'role', accepted.source_system, (p->>'correlation')::uuid,
                accepted.status, accepted.status, 'synthetic-intake-v1', 'restricted case read',
                statement_timestamp());
        END IF;
        RETURN jsonb_build_object('id', accepted.id);
    END IF;
    IF (p->>'retire')::boolean THEN
        -- A later submit with this key must also take the lock and see this record.
        INSERT INTO case_ledger.retired_intake_attempts VALUES (p->>'actor', p->>'key')
        ON CONFLICT DO NOTHING;
    END IF;
    IF EXISTS (SELECT FROM case_ledger.retired_intake_attempts
            WHERE requester_ref = p->>'actor' AND attempt_key = p->>'key') THEN
        RETURN '{"state":"retired"}'::jsonb;
    END IF;
    RETURN '{"state":"pending"}'::jsonb;
END;
$$;

COMMIT;
