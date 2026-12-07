BEGIN;

CREATE TABLE case_ledger.retired_intake_attempts (
    requester_ref text NOT NULL,
    attempt_key text NOT NULL,
    PRIMARY KEY (requester_ref, attempt_key)
);

CREATE TABLE case_ledger.intake_queue_views (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    actor_ref text NOT NULL,
    acting_role text NOT NULL,
    queue_ref text NOT NULL,
    expires_at timestamptz NOT NULL,
    case_ids uuid[] NOT NULL
);
CREATE INDEX ON case_ledger.intake_queue_views (expires_at);

CREATE FUNCTION case_ledger.find_intake_receipt(p jsonb) RETURNS case_ledger.cases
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
    ORDER BY (SELECT min(a.occurred_at) FROM case_ledger.audit a
              WHERE a.case_id = c.id AND a.reason = 'case accepted'), c.id
    LIMIT 1;
$$;

CREATE FUNCTION case_ledger.intake_attempt_lock(p jsonb) RETURNS void
LANGUAGE sql
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT pg_advisory_xact_lock(hashtextextended(
        jsonb_build_array('local-intake-attempt', p->>'actor', p->>'key')::text, 0));
$$;

CREATE FUNCTION case_ledger.submit_intake_attempt(p jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    accepted case_ledger.cases%ROWTYPE;
BEGIN
    IF p->>'role' IS DISTINCT FROM 'requester' OR p->>'actor' IS DISTINCT FROM p->>'requester' THEN
        RAISE EXCEPTION 'Requester scope required' USING ERRCODE = 'HC003';
    END IF;
    PERFORM case_ledger.intake_attempt_lock(p);
    accepted := case_ledger.find_intake_receipt(p);
    IF (accepted.id IS NOT NULL AND
            (accepted.route_ref, accepted.data_classification) IS DISTINCT FROM (p->>'route', p->>'classification'))
        OR EXISTS (SELECT FROM case_ledger.retired_intake_attempts
            WHERE requester_ref = p->>'actor' AND attempt_key = p->>'key') THEN
        RAISE EXCEPTION 'Intake attempt conflict' USING ERRCODE = 'HC001';
    END IF;
    RETURN case_ledger.submit_case(p);
END;
$$;

CREATE FUNCTION case_ledger.resolve_intake_attempt(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    accepted_id uuid;
BEGIN
    IF p->>'role' IS DISTINCT FROM 'requester' THEN
        RAISE EXCEPTION 'Requester scope required' USING ERRCODE = 'HC003';
    END IF;
    IF (p->>'retire')::boolean THEN
        PERFORM case_ledger.intake_attempt_lock(p);
    END IF;
    accepted_id := (case_ledger.find_intake_receipt(p)).id;
    IF accepted_id IS NOT NULL THEN
        RETURN jsonb_build_object('id', accepted_id);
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

CREATE FUNCTION case_ledger.page_intake_queue(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    queue_view case_ledger.intake_queue_views%ROWTYPE;
    page_after integer := coalesce((p->>'after')::integer, 0);
    page_size constant integer := 50;
    page jsonb;
BEGIN
    IF p->>'role' IS NULL OR p->>'role' NOT IN ('agent', 'restricted-agent') OR p->>'queue' IS NULL THEN
        RETURN NULL;
    END IF;
    IF p->>'view' IS NULL THEN
        DELETE FROM case_ledger.intake_queue_views WHERE expires_at <= statement_timestamp();
        INSERT INTO case_ledger.intake_queue_views (actor_ref, acting_role, queue_ref, expires_at, case_ids)
        SELECT p->>'actor', p->>'role', p->>'queue', statement_timestamp() + interval '30 minutes',
            coalesce(array_agg(c.id ORDER BY priority.requested_at NULLS LAST, c.id), '{}'::uuid[])
        FROM case_ledger.intake_osc_cases(p) c
        LEFT JOIN case_ledger.intake_priority_reviews priority ON priority.case_id = c.id
        RETURNING * INTO queue_view;
    ELSE
        SELECT * INTO queue_view FROM case_ledger.intake_queue_views
        WHERE id = (p->>'view')::uuid AND actor_ref = p->>'actor'
            AND acting_role = p->>'role' AND queue_ref = p->>'queue' AND expires_at > statement_timestamp();
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
    END IF;

    WITH eligible AS MATERIALIZED (
        SELECT c.id, c.status, c.source_system, ordered.position, priority.case_id IS NOT NULL AS priority_review
        FROM unnest(queue_view.case_ids) WITH ORDINALITY AS ordered(id, position)
        JOIN case_ledger.intake_osc_cases(p) c ON c.id = ordered.id
        LEFT JOIN case_ledger.intake_priority_reviews priority ON priority.case_id = c.id
        WHERE ordered.position > page_after
        ORDER BY ordered.position LIMIT page_size + 1
    ), shown AS MATERIALIZED (
        SELECT * FROM eligible ORDER BY position LIMIT page_size
    ), audit_reads AS (
        INSERT INTO case_ledger.audit (case_id, actor_ref, acting_role, source_system, correlation_id,
                previous_status, new_status, policy_version, reason, occurred_at)
        SELECT id, p->>'actor', p->>'role', source_system, (p->>'correlation')::uuid, status, status,
               'synthetic-intake-v1', 'restricted queue read', statement_timestamp()
        FROM shown WHERE p->>'role' = 'restricted-agent'
    )
    SELECT jsonb_build_object(
        'cases', coalesce(jsonb_agg(jsonb_build_object('id', id, 'status', status,
                    'priority_review', priority_review) ORDER BY position), '[]'::jsonb),
        'next', CASE WHEN (SELECT count(*) FROM eligible) > page_size
            THEN queue_view.id::text || ':' || max(position)::text END
    ) INTO page FROM shown;
    RETURN page;
END;
$$;

REVOKE ALL ON FUNCTION case_ledger.find_intake_receipt(jsonb), case_ledger.intake_attempt_lock(jsonb),
    case_ledger.submit_intake_attempt(jsonb), case_ledger.resolve_intake_attempt(jsonb),
    case_ledger.page_intake_queue(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.submit_intake_attempt(jsonb), case_ledger.resolve_intake_attempt(jsonb),
    case_ledger.page_intake_queue(jsonb) TO helpconnect_case_api;

COMMIT;
