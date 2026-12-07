BEGIN;
-- All three fixture boundaries must already exist.
SELECT 'case_ledger.has_acceptance_receipt(uuid)'::regprocedure,
       'case_ledger.submit_configured_intake(jsonb)'::regprocedure,
       'case_ledger.department_workspace(jsonb)'::regprocedure;

CREATE FUNCTION case_ledger.submit_published_department_case(p jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp
AS $$
DECLARE
    service_id constant text := 'moodle-access';
    browser_intake boolean := (p->'submission') ? 'answers';
    active case_ledger.current_service_policies%ROWTYPE;
    accepted uuid;
    accepted_at timestamptz;
    snapshot jsonb;
BEGIN
    IF (p->>'route',p->>'classification') IS DISTINCT FROM ('synthetic-route'::text,'internal'::text)
       OR (coalesce(p#>>'{submission,category}','') <> service_id AND
           (p#>>'{submission,category}',p#>>'{submission,answers,affected_service}')
               IS DISTINCT FROM ('access'::text,'moodle'::text)) THEN
        RAISE EXCEPTION 'Outside department service scope' USING ERRCODE='HC003';
    END IF;
    PERFORM pg_advisory_xact_lock_shared(hashtextextended('publish-service:'||service_id,0));
    SELECT * INTO active FROM case_ledger.current_service_policies WHERE service=service_id;
    IF active.version IS NULL AND browser_intake THEN
        RETURN case_ledger.submit_configured_intake(p);
    END IF;
    IF browser_intake THEN
        accepted := case_ledger.submit_intake_attempt(p);
    ELSE
        accepted := case_ledger.submit_case(p);
    END IF;
    IF case_ledger.has_acceptance_receipt(accepted) IS DISTINCT FROM true THEN
        RAISE EXCEPTION 'Incomplete case acceptance receipt';
    END IF;
    -- Only the creating transaction has this server-generated acceptance correlation.
    SELECT e.occurred_at INTO accepted_at FROM case_ledger.outbox e
    WHERE e.subject_ref=accepted AND e.event_type='case.accepted'
        AND e.correlation_id=(p->>'correlation')::uuid;
    IF NOT FOUND THEN
        RETURN accepted;
    END IF;
    IF active.version IS NULL OR active.policy->>'route' IS DISTINCT FROM 'general' THEN
        RAISE EXCEPTION 'No published department policy' USING ERRCODE='HC002';
    END IF;
    snapshot := jsonb_build_object(
        'department_workspace','1','service',service_id,'service_version',active.version,
        'response_seconds',active.policy->'response_seconds','resolution_seconds',active.policy->'resolution_seconds',
        'tasks',active.policy->'tasks','remedy_department',active.policy->'remedy_department',
        'sla_version',p#>'{policy,sla_version}','sla',p#>'{policy,sla}',
        'ola_version',p#>'{policy,ola_version}','ola',p#>'{policy,ola}');
    INSERT INTO case_ledger.local_workflows(case_id,accepted_at,policy) VALUES(accepted,accepted_at,snapshot);
    INSERT INTO case_ledger.case_service_policy(case_id,service,version) VALUES(accepted,service_id,active.version);
    IF NOT EXISTS (SELECT FROM case_ledger.local_workflows w JOIN case_ledger.case_service_policy s USING(case_id)
        WHERE w.case_id=accepted AND w.policy=snapshot AND s.service=service_id AND s.version=active.version) THEN
        RAISE EXCEPTION 'Missing published department assignment';
    END IF;
    RETURN accepted;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.submit_published_department_case(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.submit_published_department_case(jsonb) TO helpconnect_case_api;
COMMIT;
