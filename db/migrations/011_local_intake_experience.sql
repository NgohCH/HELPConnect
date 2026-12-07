BEGIN;

CREATE TABLE case_ledger.intake_priority_reviews (
    case_id uuid PRIMARY KEY REFERENCES case_ledger.cases (id),
    requested_at timestamptz NOT NULL
);

CREATE TABLE case_ledger.intake_notices (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 160),
    message text NOT NULL CHECK (length(btrim(message)) BETWEEN 1 AND 1000),
    requester_ref text CHECK (octet_length(requester_ref) BETWEEN 1 AND 200),
    action_category text NOT NULL DEFAULT 'general'
        CHECK (action_category IN ('general', 'access', 'grievance')),
    starts_at timestamptz NOT NULL,
    ends_at timestamptz NOT NULL CHECK (ends_at > starts_at)
);

CREATE VIEW case_ledger.intake_notice_archive AS
SELECT id, title, message, requester_ref, action_category, starts_at, ends_at AS archived_at
FROM case_ledger.intake_notices
WHERE ends_at <= statement_timestamp();

CREATE FUNCTION case_ledger.read_intake_notices(p jsonb) RETURNS jsonb
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT coalesce(jsonb_agg(jsonb_build_object(
                                 'title', title, 'message', message, 'action_category', action_category)
                             ORDER BY starts_at DESC, id), '[]'::jsonb)
    FROM case_ledger.intake_notices
    WHERE p->>'role' = 'requester'
        AND (requester_ref IS NULL OR requester_ref = p->>'actor')
        AND starts_at <= statement_timestamp() AND statement_timestamp() < ends_at;
$$;

CREATE FUNCTION case_ledger.intake_osc_cases(p jsonb) RETURNS SETOF case_ledger.cases
LANGUAGE sql STABLE
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT c.* FROM case_ledger.cases c
    WHERE c.osc_owner_ref = p->>'queue'
        AND c.data_classification = CASE p->>'role'
            WHEN 'agent' THEN 'internal'
            WHEN 'restricted-agent' THEN 'restricted'
        END;
$$;
REVOKE ALL ON FUNCTION case_ledger.intake_osc_cases(jsonb) FROM PUBLIC;

CREATE FUNCTION case_ledger.read_intake_case(p jsonb) RETURNS jsonb
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    WITH requester AS MATERIALIZED (
        SELECT case_ledger.read_cases(p || '{"projection":"detail"}'::jsonb) AS detail
        WHERE p->>'role' = 'requester'
    ), scoped AS MATERIALIZED (
        SELECT c.*, false AS osc_read FROM requester
        JOIN case_ledger.cases c ON c.id = (requester.detail->>'id')::uuid
        UNION ALL
        SELECT c.*, true AS osc_read FROM case_ledger.intake_osc_cases(p) c
        WHERE c.id = (p->>'id')::uuid
    ), audit_reads AS (
        INSERT INTO case_ledger.audit (case_id, actor_ref, acting_role, source_system, correlation_id,
                previous_status, new_status, policy_version, reason, occurred_at)
        SELECT id, p->>'actor', p->>'role', source_system, (p->>'correlation')::uuid, status, status,
               'synthetic-intake-v1', 'restricted case read', statement_timestamp()
        FROM scoped WHERE osc_read AND data_classification = 'restricted'
    )
    SELECT jsonb_build_object(
        'id', c.id, 'status', c.status,
        'priority_review', priority.case_id IS NOT NULL
    ) || CASE WHEN c.osc_read THEN
        jsonb_build_object('issue', coalesce(c.corrected_text, c.submission->>'text'),
                           'category', c.submission->'category',
                           'answers', c.submission->'answers')
    ELSE '{}'::jsonb END
    FROM scoped c
    LEFT JOIN case_ledger.intake_priority_reviews priority ON priority.case_id = c.id;
$$;

CREATE FUNCTION case_ledger.read_intake_queue(p jsonb) RETURNS jsonb
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    WITH cursor_case AS (
        SELECT c.id, coalesce(priority.requested_at, 'infinity'::timestamptz) AS sort_time
        FROM case_ledger.intake_osc_cases(p) c
        LEFT JOIN case_ledger.intake_priority_reviews priority ON priority.case_id = c.id
        WHERE c.id = (p->>'after')::uuid
    ), scoped AS MATERIALIZED (
        SELECT c.id, c.status, c.source_system, priority.requested_at
        FROM case_ledger.intake_osc_cases(p) c
        LEFT JOIN case_ledger.intake_priority_reviews priority ON priority.case_id = c.id
        WHERE p->>'after' IS NULL
            OR (coalesce(priority.requested_at, 'infinity'::timestamptz), c.id)
                > (SELECT sort_time, id FROM cursor_case)
        ORDER BY priority.requested_at NULLS LAST, c.id LIMIT 50
    ), audit_reads AS (
        INSERT INTO case_ledger.audit (case_id, actor_ref, acting_role, source_system, correlation_id,
                previous_status, new_status, policy_version, reason, occurred_at)
        SELECT id, p->>'actor', p->>'role', source_system, (p->>'correlation')::uuid, status, status,
               'synthetic-intake-v1', 'restricted queue read', statement_timestamp()
        FROM scoped WHERE p->>'role' = 'restricted-agent'
    )
    SELECT coalesce(jsonb_agg(jsonb_build_object('id', id, 'status', status,
                        'priority_review', requested_at IS NOT NULL)
                        ORDER BY requested_at NULLS LAST, id), '[]'::jsonb)
    FROM scoped;
$$;

CREATE FUNCTION case_ledger.request_intake_assistance(p jsonb) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    target case_ledger.cases%ROWTYPE;
    requested_at timestamptz := statement_timestamp();
    correlation uuid := (p->>'correlation')::uuid;
BEGIN
    SELECT * INTO target FROM case_ledger.cases
    WHERE id = (p->>'id')::uuid AND requester_ref = p->>'actor' AND p->>'role' = 'requester'
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    -- The action has no variable content. The case is its idempotency scope.
    INSERT INTO case_ledger.intake_priority_reviews (case_id, requested_at)
    VALUES (target.id, requested_at) ON CONFLICT DO NOTHING;
    IF FOUND THEN
        INSERT INTO case_ledger.audit (case_id, actor_ref, acting_role, source_system, correlation_id,
            previous_status, new_status, policy_version, reason, occurred_at, previous_version)
        VALUES (target.id, p->>'actor', p->>'role', target.source_system, correlation,
            target.status, target.status, 'synthetic-intake-v1', 'priority human assistance requested',
            requested_at, target.version);
        INSERT INTO case_ledger.outbox (subject_ref, event_type, schema_version, source_system,
            correlation_id, data_classification, payload, occurred_at)
        VALUES (target.id, 'case.priority_review_requested', '1.0', target.source_system, correlation,
            target.data_classification, '{}'::jsonb, requested_at);
    END IF;
    RETURN jsonb_build_object('id', target.id, 'priority_review', true);
END;
$$;

REVOKE ALL ON FUNCTION case_ledger.read_intake_notices(jsonb), case_ledger.read_intake_case(jsonb),
    case_ledger.read_intake_queue(jsonb), case_ledger.request_intake_assistance(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.read_intake_notices(jsonb), case_ledger.read_intake_case(jsonb),
    case_ledger.read_intake_queue(jsonb), case_ledger.request_intake_assistance(jsonb) TO helpconnect_case_api;

COMMIT;
