BEGIN;

ALTER FUNCTION case_ledger.manager_contributions(jsonb,timestamptz,timestamptz)
    RENAME TO manager_contributions_before_036;
CREATE FUNCTION case_ledger.manager_contributions(p jsonb, begins timestamptz, ends timestamptz)
RETURNS TABLE(id uuid,service text,assignee text,departments text[],accepted_at timestamptz,status text,
    incoming boolean,backlog boolean,repeat_case boolean,closure_events bigint,reopen_events bigint,
    student_followups bigint,first_response_seconds numeric,resolution_seconds numeric,age_seconds numeric,
    wait_user numeric,wait_department numeric,wait_vendor numeric,sla text)
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
    SELECT r.id,r.service,r.assignee,r.departments,r.accepted_at,r.status,r.incoming,r.backlog,r.repeat_case,
           r.closure_events,r.reopen_events,r.student_followups,r.first_response_seconds,r.resolution_seconds,
           r.age_seconds,r.wait_user,r.wait_department,r.wait_vendor,
           CASE WHEN NOT r.incoming THEN NULL
                WHEN NOT coalesce(w.policy ? 'response_seconds',false) AND pin.case_id IS NULL THEN r.sla
                WHEN target.seconds IS NULL OR target.seconds <= 0 THEN 'unknown'
                WHEN r.first_response_seconds <= target.seconds THEN 'met'
                WHEN r.first_response_seconds IS NOT NULL OR extract(epoch FROM ends-r.accepted_at)>=target.seconds
                    THEN 'missed'
                ELSE 'pending' END
    FROM case_ledger.manager_contributions_before_036(p,begins,ends) r
    LEFT JOIN case_ledger.local_workflows w ON w.case_id=r.id
    LEFT JOIN case_ledger.case_service_policy pin ON pin.case_id=r.id
    LEFT JOIN case_ledger.service_policy_versions v ON (v.service,v.version)=(pin.service,pin.version)
    CROSS JOIN LATERAL (SELECT coalesce(w.policy->'response_seconds',v.policy->'response_seconds') AS value) source
    CROSS JOIN LATERAL (SELECT CASE WHEN jsonb_typeof(source.value)='number'
                                    THEN (source.value #>> '{}')::numeric END AS seconds) target;
$$;
REVOKE ALL ON FUNCTION case_ledger.manager_contributions(jsonb,timestamptz,timestamptz) FROM PUBLIC;

-- Keep 028 summary/export behaviour and direct both existing API entry points through the repair.
ALTER FUNCTION case_ledger.manager_report(jsonb) RENAME TO manager_report_before_036;
REVOKE EXECUTE ON FUNCTION case_ledger.manager_report_before_036(jsonb) FROM helpconnect_case_api;
CREATE FUNCTION case_ledger.manager_report(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE result jsonb;
BEGIN
    IF p->>'projection' IS DISTINCT FROM 'operations' THEN
        RETURN case_ledger.manager_report_before_036(p);
    END IF;
    IF (p->>'role',p->>'actor') IS DISTINCT FROM ('supervisor','synthetic-osc-supervisor') THEN
        RAISE EXCEPTION 'Forbidden' USING ERRCODE='HC003';
    END IF;
    WITH events AS MATERIALIZED (
        SELECT n.case_id,n.event_id FROM case_ledger.notification_events n
        JOIN case_ledger.cases c ON c.id=n.case_id
        WHERE c.data_classification='internal' AND c.osc_owner_ref='synthetic-osc-queue'
    ), permitted AS (
        SELECT j.event_id,j.state FROM (SELECT DISTINCT case_id FROM events) cases
        LEFT JOIN case_ledger.notification_jobs j USING(case_id)
        WHERE j.event_id IS NULL OR EXISTS (SELECT FROM events e WHERE (e.case_id,e.event_id)=(j.case_id,j.event_id))
    )
    SELECT jsonb_build_object('state','observed','observed_at',statement_timestamp(),
        'backlog',count(*) FILTER (WHERE state IS NULL OR state IN ('ready','retry_wait')),
        'delivered',count(*) FILTER (WHERE state='delivered'),'dead_letter',count(*) FILTER (WHERE state='dead_letter'),
        'failed_attempts',(SELECT count(*) FROM case_ledger.notification_attempts a JOIN permitted USING(event_id)
                           WHERE a.outcome IN ('unavailable','lost_ack')),
        'last_attempt_at',(SELECT max(attempted_at) FROM case_ledger.notification_attempts JOIN permitted USING(event_id)),
        'recoveries',(SELECT count(*) FROM case_ledger.notification_recoveries JOIN permitted USING(event_id)),
        'last_recovery_at',(SELECT max(recorded_at) FROM case_ledger.notification_recoveries JOIN permitted USING(event_id)))
    INTO result FROM permitted;
    RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.manager_report(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.manager_report(jsonb) TO helpconnect_case_api;

-- Re-enable after an explicit 036 downgrade only when both repairs are present.
GRANT EXECUTE ON FUNCTION case_ledger.scoped_manager_report(jsonb) TO helpconnect_case_api;
COMMIT;
