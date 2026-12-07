BEGIN;

CREATE OR REPLACE FUNCTION case_ledger.intake_service(submission jsonb) RETURNS text
LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT CASE
        WHEN submission->>'category' = 'access'
          AND submission#>>'{answers,affected_service}' IN ('moodle','student-portal','other')
        THEN submission#>>'{answers,affected_service}'
        ELSE coalesce(submission->>'category','general') END;
$$;

CREATE FUNCTION case_ledger.published_agent_queue_page(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    labels jsonb;
    matches jsonb;
BEGIN
    IF p->>'role' IS NULL OR p->>'role' NOT IN ('agent','restricted-agent') THEN RETURN NULL; END IF;
    -- Static services are public catalogue entries. New options come only from
    -- the current queue, independently of search, priority and pagination.
    SELECT (p->'base_services') || coalesce(jsonb_object_agg(scoped.service,policy.policy->>'label')
              FILTER (WHERE policy.service IS NOT NULL),'{}') INTO labels
    FROM (SELECT DISTINCT case_ledger.intake_service(c.submission) AS service
          FROM case_ledger.intake_osc_cases(p) c) scoped
    LEFT JOIN case_ledger.current_service_policies policy ON policy.service=scoped.service;

    IF p ? 'service' AND NOT labels ? (p->>'service') THEN
        RETURN jsonb_build_object('invalid_service',true);
    END IF;
    SELECT coalesce(jsonb_agg(key),'[]') INTO matches FROM jsonb_each_text(labels)
    WHERE strpos(lower(value),lower(p->>'query'))>0;
    RETURN case_ledger.agent_queue_page(p || jsonb_build_object('matching_services',matches))
           || jsonb_build_object('services',labels);
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.published_agent_queue_page(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.published_agent_queue_page(jsonb) TO helpconnect_case_api;

COMMIT;
