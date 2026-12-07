BEGIN;
ALTER FUNCTION case_ledger.manager_report(jsonb) RENAME TO manager_report_before_043;
REVOKE EXECUTE ON FUNCTION case_ledger.manager_report_before_043(jsonb) FROM helpconnect_case_api;
CREATE FUNCTION case_ledger.manager_report(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE result jsonb;
BEGIN
    IF p->>'projection' IS DISTINCT FROM 'operations' THEN
        RETURN case_ledger.manager_report_before_043(p);
    END IF;
    IF (p->>'role',p->>'actor') IS DISTINCT FROM ('supervisor','synthetic-osc-supervisor') THEN
        RAISE EXCEPTION 'Forbidden' USING ERRCODE='HC003';
    END IF;
    WITH events AS MATERIALIZED (
        SELECT n.case_id,n.delivery_key,n.event_id FROM case_ledger.notification_events n
        JOIN case_ledger.cases c ON c.id=n.case_id
        WHERE c.data_classification='internal' AND c.osc_owner_ref='synthetic-osc-queue'
    ), permitted AS (
        SELECT j.event_id,j.state FROM (SELECT DISTINCT case_id,delivery_key FROM events) keys
        LEFT JOIN case_ledger.notification_jobs j USING(case_id,delivery_key)
        WHERE j.event_id IS NULL OR EXISTS (SELECT FROM events e WHERE (e.case_id,e.delivery_key,e.event_id)=(j.case_id,j.delivery_key,j.event_id))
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

GRANT EXECUTE ON FUNCTION case_ledger.scoped_manager_report(jsonb) TO helpconnect_case_api;
COMMIT;
