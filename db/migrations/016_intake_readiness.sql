BEGIN;

-- Exercise the ordinary intake writer and verify its records in a subtransaction.
-- The deliberate exception rolls back the entire probe, including its audit and outbox.
CREATE FUNCTION case_ledger.probe_intake_readiness() RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
SET lock_timeout = '2s'
AS $$
DECLARE
    probe_correlation uuid := gen_random_uuid();
    accepted uuid;
    verified boolean := false;
BEGIN
    IF NOT has_function_privilege('helpconnect_case_api', 'case_ledger.submit_case(jsonb)', 'EXECUTE') THEN
        RETURN false;
    END IF;

    BEGIN
        accepted := case_ledger.submit_case(jsonb_build_object(
            'actor', 'synthetic-person-a', 'role', 'requester',
            'requester', 'synthetic-person-a', 'key', 'readiness-' || probe_correlation,
            'submission', jsonb_build_object('text', 'Synthetic readiness probe', 'category', 'general'),
            'route', 'synthetic-route', 'classification', 'internal', 'correlation', probe_correlation
        ));
        SET CONSTRAINTS ALL IMMEDIATE;

        -- Count by case or probe correlation before validating the envelope so
        -- an extra malformed row cannot be hidden by the expected valid row.
        SELECT count(*) = 1 AND bool_and(
            c.status = 'NEW' AND c.source_system = 'help-connect' AND c.data_classification = 'internal'
            AND a.case_id = c.id AND a.correlation_id = probe_correlation
            AND a.reason = 'case accepted' AND a.new_status = 'NEW'
            AND a.actor_ref = c.accepted_by AND a.requester_ref = c.requester_ref
            AND a.source_system = c.source_system AND a.occurred_at = e.occurred_at
            AND e.subject_ref = c.id AND e.correlation_id = probe_correlation
            AND e.event_type = 'case.accepted' AND e.schema_version = '1.0'
            AND e.source_system = c.source_system AND e.data_classification = c.data_classification
            AND e.payload = '{}'::jsonb
        ) IS TRUE INTO verified
        FROM case_ledger.cases c
        JOIN case_ledger.audit a ON a.case_id = c.id OR a.correlation_id = probe_correlation
        JOIN case_ledger.outbox e ON e.subject_ref = c.id OR e.correlation_id = probe_correlation
        WHERE c.id = accepted;

        RAISE EXCEPTION 'Roll back synthetic readiness probe' USING ERRCODE = 'HC009';
    EXCEPTION WHEN SQLSTATE 'HC009' THEN
        RETURN verified;
    END;
END;
$$;

REVOKE ALL ON FUNCTION case_ledger.probe_intake_readiness() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.probe_intake_readiness() TO helpconnect_case_api;

COMMIT;
