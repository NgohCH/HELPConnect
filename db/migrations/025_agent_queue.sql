BEGIN;

ALTER TABLE case_ledger.intake_queue_views ADD COLUMN service_filter text;
ALTER TABLE case_ledger.intake_queue_views ADD COLUMN priority_only boolean NOT NULL DEFAULT false;

CREATE FUNCTION case_ledger.intake_service(submission jsonb) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE
        WHEN submission->>'category' = 'access' AND submission#>>'{answers,affected_service}' IN ('moodle', 'student-portal', 'other')
            THEN submission#>>'{answers,affected_service}'
        WHEN submission->>'category' IN ('access', 'grievance') THEN submission->>'category'
        ELSE 'general' END;
$$;
REVOKE ALL ON FUNCTION case_ledger.intake_service(jsonb) FROM PUBLIC;

CREATE OR REPLACE FUNCTION case_ledger.page_intake_queue(p jsonb) RETURNS jsonb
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
        INSERT INTO case_ledger.intake_queue_views (actor_ref, acting_role, queue_ref, expires_at, service_filter, priority_only, case_ids)
        SELECT p->>'actor', p->>'role', p->>'queue', statement_timestamp() + interval '30 minutes',
            p->>'service', coalesce((p->>'priority_only')::boolean, false),
            coalesce(array_agg(c.id ORDER BY priority.requested_at NULLS LAST, c.id), '{}'::uuid[])
        FROM case_ledger.intake_osc_cases(p) c
        LEFT JOIN case_ledger.intake_priority_reviews priority ON priority.case_id = c.id
        WHERE (p->>'service' IS NULL OR case_ledger.intake_service(c.submission) = p->>'service')
            AND (NOT coalesce((p->>'priority_only')::boolean, false) OR priority.case_id IS NOT NULL)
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
        SELECT c.id, c.status, c.source_system, ordered.position, priority.case_id IS NOT NULL AS priority_review,
            left(coalesce(c.corrected_text, c.submission->>'text', ''), 120) AS subject,
            case_ledger.intake_service(c.submission) AS service
        FROM unnest(queue_view.case_ids) WITH ORDINALITY AS ordered(id, position)
        JOIN case_ledger.intake_osc_cases(p) c ON c.id = ordered.id
        LEFT JOIN case_ledger.intake_priority_reviews priority ON priority.case_id = c.id
        WHERE ordered.position > page_after
            AND (queue_view.service_filter IS NULL OR case_ledger.intake_service(c.submission) = queue_view.service_filter)
            AND (NOT queue_view.priority_only OR priority.case_id IS NOT NULL)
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
        'cases', coalesce(jsonb_agg(jsonb_build_object('id', id, 'status', status, 'priority_review', priority_review)
                    || CASE WHEN (p->>'workspace')::boolean THEN jsonb_build_object('subject', subject, 'service', service)
                            ELSE '{}'::jsonb END ORDER BY position), '[]'::jsonb),
        'next', CASE WHEN (SELECT count(*) FROM eligible) > page_size
            THEN queue_view.id::text || ':' || max(position)::text END
    ) INTO page FROM shown;
    IF p->>'role' = 'restricted-agent' AND EXISTS (
        SELECT FROM jsonb_array_elements(page->'cases') AS item
        WHERE NOT EXISTS (SELECT FROM case_ledger.audit a
            WHERE a.case_id = (item->>'id')::uuid AND a.actor_ref = p->>'actor' AND a.acting_role = p->>'role'
                AND a.correlation_id = (p->>'correlation')::uuid AND a.reason = 'restricted queue read')
    ) THEN
        RAISE EXCEPTION 'Incomplete restricted queue audit';
    END IF;
    RETURN page;
END;
$$;

COMMIT;
