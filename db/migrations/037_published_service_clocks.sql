BEGIN;
ALTER TABLE case_ledger.service_alerts ADD COLUMN policy_version integer;
CREATE INDEX due_service_clocks ON case_ledger.service_alerts(warn_at,id) WHERE policy_version IS NOT NULL;
CREATE UNIQUE INDEX service_policy_watch ON case_ledger.service_alerts(case_id) WHERE policy_version IS NOT NULL;

-- The service thresholds use UTC elapsed time from the original durable acceptance.
CREATE FUNCTION case_ledger.enrol_service_clock(target uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    expected record;
    watch case_ledger.service_alerts%ROWTYPE;
BEGIN
    SELECT c.id,c.osc_owner_ref,c.data_classification,s.version,
        w.accepted_at + make_interval(secs => (w.policy->>'response_seconds')::int) AS warn_at,
        w.accepted_at + make_interval(secs => (w.policy->>'resolution_seconds')::int) AS escalate_at
        INTO expected
    FROM case_ledger.cases c JOIN case_ledger.local_workflows w ON w.case_id=c.id
    JOIN case_ledger.case_service_policy s ON s.case_id=c.id
    JOIN case_ledger.service_policy_versions v ON v.service=s.service AND v.version=s.version
    WHERE c.id=target AND w.policy->>'department_workspace'='1'
      AND s.service=w.policy->>'service' AND s.version=(w.policy->>'service_version')::int
      AND w.policy->'response_seconds'=v.policy->'response_seconds'
      AND w.policy->'resolution_seconds'=v.policy->'resolution_seconds';
    IF NOT FOUND THEN
        IF EXISTS (SELECT FROM case_ledger.local_workflows w WHERE w.case_id=target AND w.policy ? 'service_version') THEN
            RAISE EXCEPTION 'Invalid pinned service clock';
        END IF;
        RETURN;
    END IF;
    INSERT INTO case_ledger.service_alerts(id,case_id,warn_at,escalate_at,owner_ref,classification,policy_version)
    VALUES(gen_random_uuid(),target,expected.warn_at,expected.escalate_at,expected.osc_owner_ref,
           expected.data_classification,expected.version)
    RETURNING * INTO STRICT watch;
    IF (watch.case_id,watch.warn_at,watch.escalate_at,watch.owner_ref,watch.classification,watch.policy_version)
       IS DISTINCT FROM (target,expected.warn_at,expected.escalate_at,expected.osc_owner_ref,
                         expected.data_classification,expected.version) THEN
        RAISE EXCEPTION 'Invalid scheduled service clock';
    END IF;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.enrol_service_clock(uuid) FROM PUBLIC;

CREATE FUNCTION case_ledger.schedule_pinned_clock() RETURNS trigger LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM case_ledger.enrol_service_clock(NEW.case_id);
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.schedule_pinned_clock() FROM PUBLIC;
LOCK TABLE case_ledger.case_service_policy IN SHARE ROW EXCLUSIVE MODE;
CREATE TRIGGER schedule_pinned_clock AFTER INSERT ON case_ledger.case_service_policy
FOR EACH ROW EXECUTE FUNCTION case_ledger.schedule_pinned_clock();
SELECT case_ledger.enrol_service_clock(case_id) FROM case_ledger.case_service_policy;

CREATE FUNCTION case_ledger.service_target_result(due_at timestamptz, achieved timestamptz, stopped timestamptz,
                                                   observed timestamptz) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
    SELECT jsonb_build_object('due_at',due_at,'finished_at',coalesce(achieved,stopped),'status',
        CASE WHEN achieved IS NOT NULL THEN CASE WHEN achieved <= due_at THEN 'met' ELSE 'late' END
             WHEN stopped IS NOT NULL THEN 'stopped'
             WHEN observed >= due_at THEN 'overdue' ELSE 'pending' END)
$$;
REVOKE ALL ON FUNCTION case_ledger.service_target_result(timestamptz,timestamptz,timestamptz,timestamptz) FROM PUBLIC;

CREATE FUNCTION case_ledger.service_targets(target uuid, observed timestamptz) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog,pg_temp AS $$
    WITH outcomes AS (
        SELECT min(a.occurred_at) FILTER (WHERE a.new_status='RESOLVED') AS resolved,
               min(a.occurred_at) FILTER (WHERE a.new_status IN ('WITHDRAWN','CLOSED_UNRESOLVED','CLOSED_RESOLVED')) AS stopped
        FROM case_ledger.audit a WHERE a.case_id=target AND a.previous_status IS DISTINCT FROM a.new_status
          AND a.occurred_at<=observed
    ), public_reply AS (
        SELECT min(recorded_at) AS answered FROM case_ledger.case_messages
        WHERE case_id=target AND recorded_at<=observed AND author_role IN ('agent','restricted-agent')
          AND kind IN ('reply','request_information','propose_resolution')
    )
    SELECT jsonb_build_object('version',w.policy_version,
        'response',case_ledger.service_target_result(w.warn_at,
            CASE WHEN answered <= coalesce(stopped,'infinity') THEN answered END,stopped,observed),
        'resolution',case_ledger.service_target_result(w.escalate_at,
            CASE WHEN resolved <= coalesce(stopped,'infinity') THEN resolved END,stopped,observed))
    FROM case_ledger.service_alerts w CROSS JOIN outcomes CROSS JOIN public_reply
    WHERE w.case_id=target AND w.policy_version IS NOT NULL
      AND NOT EXISTS (SELECT FROM case_ledger.local_workflow_actions a WHERE a.case_id=target
          AND a.outcome->'contract' IS DISTINCT FROM CASE WHEN a.request->>'action'='connector_result'
              THEN '3'::jsonb ELSE '4'::jsonb END)
$$;
REVOKE ALL ON FUNCTION case_ledger.service_targets(uuid,timestamptz) FROM PUBLIC;

ALTER FUNCTION case_ledger.read_local_workflow(jsonb) RENAME TO read_workflow_without_service_clock;
REVOKE ALL ON FUNCTION case_ledger.read_workflow_without_service_clock(jsonb) FROM helpconnect_case_api;
CREATE FUNCTION case_ledger.read_local_workflow(p jsonb) RETURNS jsonb LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    record jsonb := case_ledger.read_workflow_without_service_clock(p);
    targets jsonb;
BEGIN
    IF record IS NOT NULL AND p->>'department_workspace'='1' AND record ? 'as_of' THEN
        targets := case_ledger.service_targets((record->>'id')::uuid,(record->>'as_of')::timestamptz);
        IF targets IS NOT NULL THEN RETURN record || jsonb_build_object('service_targets',targets); END IF;
    END IF;
    RETURN record;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.read_local_workflow(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.read_local_workflow(jsonb) TO helpconnect_case_api;

ALTER FUNCTION case_ledger.service_alert_command(jsonb) RENAME TO manual_service_alert_command;
REVOKE ALL ON FUNCTION case_ledger.manual_service_alert_command(jsonb) FROM helpconnect_notification_admin;
CREATE FUNCTION case_ledger.service_alert_command(p jsonb) RETURNS jsonb LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    watch case_ledger.service_alerts%ROWTYPE;
    observed timestamptz := (p->>'at')::timestamptz;
    cmd text := p->>'action';
    targets jsonb;
    step_kind text;
    event uuid;
BEGIN
    SELECT * INTO watch FROM case_ledger.service_alerts WHERE id=(p->>'id')::uuid AND policy_version IS NOT NULL FOR UPDATE;
    IF NOT FOUND THEN RETURN case_ledger.manual_service_alert_command(p); END IF;
    IF cmd IS NULL OR cmd NOT IN ('observe','acknowledge','resolve') OR observed IS NULL OR NOT isfinite(observed) THEN
        RAISE EXCEPTION 'Ineligible policy clock command' USING ERRCODE='HC006';
    END IF;
    PERFORM FROM case_ledger.cases c WHERE c.id=watch.case_id AND c.osc_owner_ref=watch.owner_ref
        AND c.data_classification=watch.classification AND c.source_system='help-connect' FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Alert unavailable' USING ERRCODE='HC004'; END IF;
    targets := case_ledger.service_targets(watch.case_id,observed);
    IF targets IS NULL THEN RAISE EXCEPTION 'Alert unavailable' USING ERRCODE='HC004'; END IF;
    FOREACH step_kind IN ARRAY ARRAY['warning','escalated','acknowledged','resolved'] LOOP
        IF EXISTS (SELECT FROM case_ledger.service_alert_steps s WHERE s.alert_id=watch.id AND s.kind IN (step_kind,'resolved')) THEN CONTINUE; END IF;
        IF step_kind='warning' AND (cmd<>'observe' OR targets#>>'{response,status}' IS DISTINCT FROM 'overdue') THEN CONTINUE; END IF;
        IF step_kind='escalated' AND (cmd<>'observe' OR targets#>>'{resolution,status}' IS DISTINCT FROM 'overdue'
            OR EXISTS (SELECT FROM case_ledger.service_alert_steps s WHERE s.alert_id=watch.id AND s.kind='acknowledged')) THEN CONTINUE; END IF;
        IF (step_kind='acknowledged' AND cmd<>'acknowledge') OR (step_kind='resolved' AND cmd<>'resolve') THEN CONTINUE; END IF;
        IF step_kind IN ('acknowledged','resolved') AND NOT EXISTS (SELECT FROM case_ledger.service_alert_steps s
                WHERE s.alert_id=watch.id AND s.kind IN ('warning','escalated')) THEN
            RAISE EXCEPTION 'Ineligible alert transition' USING ERRCODE='HC006';
        END IF;
        INSERT INTO case_ledger.outbox(subject_ref,event_type,schema_version,source_system,correlation_id,
                 data_classification,payload,occurred_at)
        VALUES(watch.case_id,'case.service_alert','1.0','help-connect',gen_random_uuid(),watch.classification,'{}',observed)
        RETURNING event_id INTO STRICT event;
        INSERT INTO case_ledger.service_alert_steps VALUES(watch.id,step_kind,event);
        IF NOT FOUND THEN RAISE EXCEPTION 'Missing service notification step'; END IF;
    END LOOP;
    SELECT s.kind INTO step_kind FROM case_ledger.service_alert_steps s WHERE s.alert_id=watch.id
    ORDER BY array_position(ARRAY['resolved','acknowledged','escalated','warning'],s.kind) LIMIT 1;
    RETURN jsonb_build_object('id',watch.id,'state',coalesce(step_kind,'scheduled'));
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.service_alert_command(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.service_alert_command(jsonb) TO helpconnect_notification_admin;

ALTER FUNCTION case_ledger.process_notification(jsonb) RENAME TO deliver_queued_notification;
REVOKE ALL ON FUNCTION case_ledger.deliver_queued_notification(jsonb) FROM helpconnect_notification_worker;
CREATE FUNCTION case_ledger.process_notification(p jsonb) RETURNS jsonb LANGUAGE plpgsql
SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    observed timestamptz := coalesce((p->>'at')::timestamptz,clock_timestamp());
    pending uuid;
BEGIN
    IF NOT isfinite(observed) THEN RAISE EXCEPTION 'Invalid synthetic observation' USING ERRCODE='22023'; END IF;
    IF p->>'event_id' IS NULL THEN
        SELECT w.id INTO pending FROM case_ledger.service_alerts w JOIN case_ledger.cases c ON c.id=w.case_id
        CROSS JOIN LATERAL (SELECT case_ledger.service_targets(w.case_id,observed) AS clocks) timing
        WHERE w.policy_version IS NOT NULL AND w.warn_at<=observed AND c.osc_owner_ref=w.owner_ref
            AND c.data_classification=w.classification AND c.source_system='help-connect'
            AND NOT EXISTS (SELECT FROM case_ledger.service_alert_steps s WHERE s.alert_id=w.id AND s.kind='resolved')
            AND ((clocks#>>'{response,status}'='overdue' AND NOT EXISTS
                  (SELECT FROM case_ledger.service_alert_steps s WHERE s.alert_id=w.id AND s.kind='warning'))
             OR (clocks#>>'{resolution,status}'='overdue' AND NOT EXISTS
                  (SELECT FROM case_ledger.service_alert_steps s WHERE s.alert_id=w.id AND s.kind IN ('acknowledged','escalated'))))
        ORDER BY w.warn_at,w.id LIMIT 1 FOR UPDATE OF w SKIP LOCKED;
        IF FOUND THEN
            PERFORM case_ledger.service_alert_command(jsonb_build_object('id',pending,'action','observe','at',observed));
        END IF;
    END IF;
    RETURN case_ledger.deliver_queued_notification(p);
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.process_notification(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.process_notification(jsonb) TO helpconnect_notification_worker;
COMMIT;
