BEGIN;
ALTER TABLE case_ledger.notification_jobs DROP CONSTRAINT notification_jobs_case_id_key,
    ADD COLUMN delivery_key text NOT NULL DEFAULT 'acceptance',
    ADD UNIQUE(case_id,delivery_key);
ALTER TABLE case_ledger.notification_fixture_receipts DROP CONSTRAINT notification_fixture_receipts_case_id_key;
CREATE TABLE case_ledger.service_notification_rules (
    kind text PRIMARY KEY,
    enabled boolean NOT NULL DEFAULT true
);
INSERT INTO case_ledger.service_notification_rules(kind) VALUES
    ('reply'),('request_information'),('propose_resolution'),('assignment'),('wait'),('closure'),
    ('warning'),('escalated'),('acknowledged'),('resolved');
CREATE TABLE case_ledger.service_alerts (
    id uuid PRIMARY KEY, case_id uuid NOT NULL REFERENCES case_ledger.cases,
    warn_at timestamptz NOT NULL, escalate_at timestamptz NOT NULL,
    owner_ref text NOT NULL, classification text NOT NULL,
    CHECK(warn_at <= escalate_at)
);
CREATE TABLE case_ledger.service_alert_steps (
    alert_id uuid NOT NULL REFERENCES case_ledger.service_alerts, kind text NOT NULL,
    event_id uuid NOT NULL UNIQUE REFERENCES case_ledger.outbox,
    PRIMARY KEY(alert_id,kind)
);

CREATE OR REPLACE VIEW case_ledger.notification_events AS
SELECT e.event_id, c.id AS case_id, c.requester_ref AS recipient_ref, e.occurred_at, 'acceptance'::text AS delivery_key
FROM case_ledger.outbox e
JOIN case_ledger.cases c ON c.id = e.subject_ref
WHERE e.event_type = 'case.accepted' AND e.schema_version = '1.0'
    AND e.source_system = 'help-connect' AND c.source_system = e.source_system
    AND e.data_classification = c.data_classification AND e.payload = '{}'::jsonb
    AND c.requester_ref IN ('synthetic-person-a', 'synthetic-person-b')
    AND EXISTS (
        SELECT 1 FROM case_ledger.audit a
        WHERE a.case_id = c.id AND a.correlation_id = e.correlation_id
            AND a.source_system = e.source_system AND a.occurred_at = e.occurred_at
            AND a.reason = 'case accepted' AND a.new_status = 'NEW'
            AND a.actor_ref = c.accepted_by AND a.requester_ref = c.requester_ref
    )
UNION ALL
SELECT e.event_id, c.id, c.requester_ref, e.occurred_at, 'update:' || e.correlation_id
FROM case_ledger.outbox e JOIN case_ledger.cases c ON c.id=e.subject_ref
JOIN case_ledger.audit a ON a.case_id=c.id AND a.correlation_id=e.correlation_id
    AND a.requester_ref=c.requester_ref AND a.source_system=e.source_system AND a.occurred_at=e.occurred_at
LEFT JOIN case_ledger.case_messages m ON m.case_id=c.id AND m.message_id::text=e.payload->>'message_id'
JOIN case_ledger.service_notification_rules r ON r.enabled AND r.kind=CASE
    WHEN e.event_type='case.conversation' AND m.author_role IN ('agent','restricted-agent')
         AND a.reason=m.kind AND m.recorded_at=e.occurred_at THEN m.kind
    WHEN e.event_type='case.workflow_updated' AND a.new_version::text=e.payload->>'version' THEN
        CASE WHEN a.new_status IN ('WAITING_USER','WAITING_THIRD_PARTY') THEN 'wait'
             WHEN a.new_status IN ('CLOSED_RESOLVED','CLOSED_UNRESOLVED') THEN 'closure'
             WHEN a.new_status='ASSIGNED' THEN 'assignment' END
    WHEN e.event_type='case.withdrawn' AND a.new_status='WITHDRAWN' THEN 'closure' END
WHERE e.source_system='help-connect' AND c.source_system=e.source_system AND e.schema_version='1.0'
    AND e.data_classification=c.data_classification AND c.requester_ref IN ('synthetic-person-a','synthetic-person-b')
UNION ALL
SELECT e.event_id,c.id,
    CASE c.data_classification WHEN 'internal' THEN 'synthetic-osc-agent' ELSE 'synthetic-restricted-osc-agent' END,
    e.occurred_at,'alert:' || s.alert_id || ':' || s.kind
FROM case_ledger.service_alert_steps s JOIN case_ledger.service_alerts t ON t.id=s.alert_id
JOIN case_ledger.outbox e ON e.event_id=s.event_id JOIN case_ledger.cases c ON c.id=t.case_id
JOIN case_ledger.service_notification_rules r ON r.kind=s.kind AND r.enabled
WHERE e.subject_ref=c.id AND e.source_system='help-connect' AND c.source_system=e.source_system
    AND e.event_type='case.service_alert' AND e.schema_version='1.0'
    AND c.osc_owner_ref=t.owner_ref AND c.data_classification=t.classification
    AND e.data_classification=c.data_classification AND c.osc_owner_ref =
        CASE c.data_classification WHEN 'internal' THEN 'synthetic-osc-queue' ELSE 'synthetic-restricted-osc' END;

CREATE OR REPLACE FUNCTION case_ledger.process_notification(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    requested_event uuid := (p ->> 'event_id')::uuid;
    simulation text := p ->> 'outcome';
    selected case_ledger.notification_events%ROWTYPE;
    job case_ledger.notification_jobs%ROWTYPE;
    attempted_at timestamptz;
    attempt_number smallint;
    attempt_outcome text;
    next_state text;
    next_due timestamptz;
BEGIN
    IF simulation IS NULL OR simulation NOT IN ('success', 'unavailable', 'lost_ack') THEN
        RAISE EXCEPTION 'Invalid synthetic notification outcome' USING ERRCODE = '22023';
    END IF;

    SELECT v.* INTO selected
    FROM case_ledger.notification_events v
    JOIN case_ledger.outbox e ON e.event_id = v.event_id
    LEFT JOIN case_ledger.notification_jobs j ON j.case_id = v.case_id AND j.delivery_key = v.delivery_key
    WHERE (requested_event IS NULL OR v.event_id = requested_event)
        AND (j.event_id IS NULL OR (
            j.event_id = v.event_id AND j.state IN ('ready', 'retry_wait')
            AND j.next_attempt_at <= clock_timestamp()
        ))
    ORDER BY COALESCE(j.next_attempt_at, v.occurred_at), v.event_id
    LIMIT 1 FOR UPDATE OF e SKIP LOCKED;

    IF NOT FOUND THEN
        RETURN '{"state":"idle"}'::jsonb;
    END IF;

    INSERT INTO case_ledger.notification_jobs (event_id, case_id, delivery_key, state, attempts, next_attempt_at)
    VALUES (selected.event_id, selected.case_id, selected.delivery_key, 'ready', 0, clock_timestamp())
    ON CONFLICT (case_id, delivery_key) DO NOTHING;

    -- The outbox row lock scopes worker concurrency. Recheck the job after
    -- the lock because the scheduler may have read an earlier snapshot.
    SELECT j.* INTO job FROM case_ledger.notification_jobs j WHERE j.case_id = selected.case_id AND j.delivery_key = selected.delivery_key;
    IF job.event_id IS DISTINCT FROM selected.event_id OR job.state NOT IN ('ready', 'retry_wait')
        OR job.next_attempt_at > clock_timestamp() THEN
        RETURN '{"state":"idle"}'::jsonb;
    END IF;

    attempted_at := clock_timestamp();
    attempt_number := job.attempts + 1;
    attempt_outcome := CASE WHEN simulation = 'success' THEN 'delivered' ELSE simulation END;

    -- The provider double stores its own durable receipt once per event.
    -- A lost acknowledgement can leave a receipt with an unconfirmed job.
    IF simulation <> 'unavailable' THEN
        INSERT INTO case_ledger.notification_fixture_receipts (event_id, case_id, recipient_ref, received_at)
        VALUES (selected.event_id, selected.case_id, selected.recipient_ref, attempted_at)
        ON CONFLICT (event_id) DO NOTHING;
    END IF;

    IF attempt_outcome = 'delivered' THEN
        next_state := 'delivered';
    ELSIF attempt_number < 3 THEN
        next_state := 'retry_wait';
        next_due := attempted_at + (CASE attempt_number WHEN 1 THEN 1 ELSE 2 END) * interval '1 second';
    ELSE
        next_state := 'dead_letter';
    END IF;

    INSERT INTO case_ledger.notification_attempts (event_id, attempt, outcome, attempted_at)
    VALUES (selected.event_id, attempt_number, attempt_outcome, attempted_at);
    UPDATE case_ledger.notification_jobs
    SET state = next_state, attempts = attempt_number, next_attempt_at = next_due
    WHERE event_id = selected.event_id;

    IF next_state = 'dead_letter' THEN
        INSERT INTO case_ledger.notification_escalations (event_id, escalated_at)
        VALUES (selected.event_id, attempted_at) ON CONFLICT (event_id) DO NOTHING;
    END IF;

    RETURN jsonb_build_object('state', next_state, 'event_id', selected.event_id, 'attempt', attempt_number);
END;
$$;

CREATE FUNCTION case_ledger.service_alert_command(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    alert uuid := (p->>'id')::uuid;
    command text := p->>'action';
    observed timestamptz := (p->>'at')::timestamptz;
    watch case_ledger.service_alerts%ROWTYPE;
    target case_ledger.cases%ROWTYPE;
    step text;
    event uuid;
BEGIN
    PERFORM pg_advisory_xact_lock(hashtextextended('service-alert:' || alert,0));
    IF command='schedule' THEN
        SELECT * INTO target FROM case_ledger.cases WHERE id=(p->>'case_id')::uuid
            AND source_system='help-connect' FOR SHARE;
        IF NOT FOUND THEN RAISE EXCEPTION 'Case unavailable' USING ERRCODE='HC004'; END IF;
        INSERT INTO case_ledger.service_alerts(id,case_id,warn_at,escalate_at,owner_ref,classification)
        VALUES(alert,target.id,(p->>'warn_at')::timestamptz,(p->>'escalate_at')::timestamptz,
               target.osc_owner_ref,target.data_classification) ON CONFLICT (id) DO NOTHING;
    END IF;
    SELECT * INTO watch FROM case_ledger.service_alerts WHERE id=alert FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'Alert unavailable' USING ERRCODE='HC004'; END IF;
    IF command='schedule' AND (watch.case_id,watch.warn_at,watch.escalate_at) IS DISTINCT FROM
        ((p->>'case_id')::uuid,(p->>'warn_at')::timestamptz,(p->>'escalate_at')::timestamptz) THEN
        RAISE EXCEPTION 'Conflicting alert' USING ERRCODE='HC001';
    END IF;
    IF command <> 'schedule' AND observed IS NULL THEN RAISE EXCEPTION 'Clock required'; END IF;
    IF command NOT IN ('schedule','observe','acknowledge','resolve') THEN RAISE EXCEPTION 'Unknown action'; END IF;
    IF command <> 'schedule' THEN
        SELECT * INTO STRICT target FROM case_ledger.cases WHERE id=watch.case_id FOR SHARE;
        IF (target.osc_owner_ref,target.data_classification) IS DISTINCT FROM
           (watch.owner_ref,watch.classification) THEN RAISE EXCEPTION 'Alert unavailable' USING ERRCODE='HC004'; END IF;
    END IF;
    FOREACH step IN ARRAY ARRAY['warning','escalated','acknowledged','resolved'] LOOP
        IF command='schedule' OR EXISTS(SELECT FROM case_ledger.service_alert_steps WHERE alert_id=alert AND kind=step)
           OR EXISTS(SELECT FROM case_ledger.service_alert_steps WHERE alert_id=alert AND kind='resolved') THEN CONTINUE; END IF;
        IF step='warning' AND (command<>'observe' OR observed<watch.warn_at) THEN CONTINUE; END IF;
        IF step='escalated' AND (command<>'observe' OR observed<watch.escalate_at
            OR EXISTS(SELECT FROM case_ledger.service_alert_steps WHERE alert_id=alert AND kind='acknowledged')) THEN CONTINUE; END IF;
        IF step='acknowledged' AND command<>'acknowledge' THEN CONTINUE; END IF;
        IF step='resolved' AND command<>'resolve' THEN CONTINUE; END IF;
        IF step IN ('acknowledged','resolved') AND NOT EXISTS (
            SELECT FROM case_ledger.service_alert_steps WHERE alert_id=alert AND kind='warning'
        ) THEN RAISE EXCEPTION 'Ineligible alert transition' USING ERRCODE='HC006'; END IF;
        INSERT INTO case_ledger.outbox(subject_ref,event_type,schema_version,source_system,correlation_id,
            data_classification,payload,occurred_at) VALUES(watch.case_id,'case.service_alert','1.0',
            target.source_system,gen_random_uuid(),target.data_classification,'{}',observed)
            RETURNING event_id INTO STRICT event;
        INSERT INTO case_ledger.service_alert_steps VALUES(alert,step,event);
        IF NOT FOUND THEN RAISE EXCEPTION 'Missing alert step'; END IF;
    END LOOP;
    SELECT kind INTO step FROM case_ledger.service_alert_steps WHERE alert_id=alert
        ORDER BY array_position(ARRAY['resolved','acknowledged','escalated','warning'],kind) LIMIT 1;
    RETURN jsonb_build_object('id',alert,'state',coalesce(step,'scheduled'));
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.service_alert_command(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.service_alert_command(jsonb) TO helpconnect_notification_admin;

COMMIT;
