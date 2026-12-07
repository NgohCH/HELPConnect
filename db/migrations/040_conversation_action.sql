BEGIN;
CREATE OR REPLACE FUNCTION case_ledger.read_intake_case(p jsonb) RETURNS jsonb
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
    WHEN c.status NOT IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED','WITHDRAWN') THEN
        jsonb_build_object('conversation_action',(
            SELECT CASE WHEN m.kind='reply' THEN 'student_reply' ELSE m.kind END
            FROM case_ledger.case_messages m WHERE m.case_id=c.id
              AND (m.kind IN ('request_information','propose_resolution','confirm','dispute')
                   OR (m.kind='reply' AND m.author_role='requester'))
            ORDER BY (m.kind='propose_resolution' AND NOT EXISTS (
                SELECT FROM case_ledger.case_messages later WHERE later.case_id=m.case_id
                AND (later.proposal=m.message_id OR
                    (later.kind='propose_resolution' AND later.sequence>m.sequence)))) DESC,
                m.sequence DESC LIMIT 1))
    ELSE '{}'::jsonb END
    FROM scoped c
    LEFT JOIN case_ledger.intake_priority_reviews priority ON priority.case_id = c.id;
$$;
COMMIT;
