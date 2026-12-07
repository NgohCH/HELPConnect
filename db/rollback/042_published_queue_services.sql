BEGIN;

DROP FUNCTION case_ledger.published_agent_queue_page(jsonb);

CREATE OR REPLACE FUNCTION case_ledger.intake_service(submission jsonb) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE
        WHEN submission->>'category' = 'access' AND submission#>>'{answers,affected_service}' IN ('moodle', 'student-portal', 'other')
            THEN submission#>>'{answers,affected_service}'
        WHEN submission->>'category' IN ('access', 'grievance') THEN submission->>'category'
        ELSE 'general' END;
$$;

COMMIT;
