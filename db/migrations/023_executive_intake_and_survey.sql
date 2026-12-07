BEGIN;

-- Preserve the installed 018 implementation and grants for a reversible upgrade.
ALTER FUNCTION case_ledger.executive_report(integer, text) RENAME TO executive_report_before_023;
REVOKE ALL ON FUNCTION case_ledger.executive_report_before_023(integer, text) FROM helpconnect_case_api;

-- One aggregate input per closed September and service, with no identity or free text.
CREATE TABLE IF NOT EXISTS case_ledger.executive_survey_sample (
    academic_year integer NOT NULL CHECK (academic_year BETWEEN 2000 AND 2100),
    service text NOT NULL CHECK (service IN ('general', 'moodle-access')),
    invited integer NOT NULL CHECK (invited >= 0),
    respondents integer NOT NULL CHECK (respondents BETWEEN 0 AND invited),
    responses integer NOT NULL CHECK (responses >= respondents AND (respondents > 0 OR responses = 0)),
    PRIMARY KEY (academic_year, service)
);

CREATE FUNCTION case_ledger.executive_report(report_year integer, report_service text)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp AS $$
    WITH period AS (
        SELECT ep.*, make_timestamptz(academic_year, 9, 1, 0, 0, 0, 'Asia/Kuala_Lumpur') AS starts,
            make_timestamptz(academic_year, 10, 1, 0, 0, 0, 'Asia/Kuala_Lumpur') AS ends
        FROM case_ledger.executive_population ep
        WHERE academic_year BETWEEN report_year - 2 AND report_year AND service = report_service
    ), members AS (
        SELECT p.academic_year, c.id, c.requester_ref
        FROM case_ledger.cases c CROSS JOIN period p
        WHERE p.ends <= statement_timestamp()
          AND c.source_system = 'help-connect' AND c.data_classification = 'internal'
          AND c.osc_owner_ref = 'synthetic-osc-queue' AND c.route_ref = 'synthetic-route'
          AND (c.submission->>'category' = p.service
               OR (p.service = 'moodle-access' AND c.submission->>'category' = 'access'
                   AND c.submission #>> '{answers,affected_service}' = 'moodle'))
          AND EXISTS (SELECT FROM case_ledger.audit a WHERE a.case_id = c.id
                      AND a.reason = 'case accepted' AND a.new_status = 'NEW'
                      AND a.occurred_at >= p.starts AND a.occurred_at < p.ends)
    ), outcome_members AS (
        SELECT m.requester_ref, (SELECT a.new_status = 'CLOSED_RESOLVED'
            FROM case_ledger.audit a WHERE a.case_id = m.id AND a.occurred_at < p.ends
            ORDER BY a.occurred_at DESC, a.new_version DESC NULLS LAST, a.id DESC LIMIT 1) AS closed
        FROM members m JOIN period p USING (academic_year) WHERE p.academic_year = report_year
    ), outcomes AS (
        SELECT jsonb_build_object('state', 'observed', 'closed_resolved', count(*) FILTER (WHERE closed),
            'other', count(*) FILTER (WHERE NOT closed)) AS result
        FROM outcome_members
        HAVING count(DISTINCT requester_ref) FILTER (WHERE closed) >= 3
            AND count(DISTINCT requester_ref) FILTER (WHERE NOT closed) >= 3
    ), releasable AS (
        SELECT p.academic_year, p.population, count(*) AS cases,
            round(count(*) * 100.0 / p.population, 2) AS cases_per_100
        FROM period p JOIN members m USING (academic_year)
        GROUP BY p.academic_year, p.population
        HAVING count(DISTINCT requester_ref) >= 3
            AND p.population - count(DISTINCT requester_ref) >= 3
    )
    SELECT jsonb_build_object(
        'service', report_service, 'academic_year', report_year,
        'provenance', 'Synthetic case acceptance audit and locally supplied service population, September (Asia/Kuala_Lumpur).',
        'observation', coalesce((SELECT jsonb_build_object('state', 'observed',
            'cases', cases, 'population', population, 'cases_per_100', cases_per_100,
            'outcomes', coalesce((SELECT result FROM outcomes), '{"state":"unavailable"}'::jsonb))
            FROM releasable WHERE academic_year = report_year), '{"state":"unavailable"}'::jsonb),
        'feedback', coalesce((SELECT jsonb_build_object('state', 'observed', 'response_count', s.responses,
            'provenance', 'Synthetic aggregate Survey sample')
            FROM case_ledger.executive_survey_sample s JOIN releasable r USING (academic_year)
            WHERE s.academic_year = report_year AND s.service = report_service
              AND s.respondents >= 3 AND s.invited - s.respondents >= 3),
            '{"state":"insufficient_data"}'::jsonb),
        'forecast', coalesce((SELECT jsonb_build_object('state', 'estimated',
            'academic_year', report_year + 1,
            'cases_per_100', round(sum(cases) * 100.0 / sum(population), 2),
            'observed_range_per_100', jsonb_build_array(min(cases_per_100), max(cases_per_100)),
            'uncertainty', 'Historical variation across three September rates. Future demand may fall outside this range.',
            'samples', jsonb_agg(to_jsonb(r) ORDER BY academic_year))
            FROM releasable r HAVING count(*) = 3), '{"state":"insufficient_data"}'::jsonb)
    )
$$;
REVOKE ALL ON FUNCTION case_ledger.executive_report(integer, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.executive_report(integer, text) TO helpconnect_case_api;

COMMIT;
