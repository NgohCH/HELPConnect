BEGIN;

CREATE VIEW case_ledger.notification_events AS
SELECT e.event_id, c.id AS case_id, c.requester_ref AS recipient_ref, e.occurred_at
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
    );

CREATE TABLE case_ledger.notification_jobs (
    event_id uuid PRIMARY KEY REFERENCES case_ledger.outbox(event_id),
    case_id uuid NOT NULL UNIQUE REFERENCES case_ledger.cases(id),
    state text NOT NULL CHECK (state IN ('ready', 'retry_wait', 'delivered', 'dead_letter')),
    attempts smallint NOT NULL CHECK (attempts BETWEEN 0 AND 4),
    next_attempt_at timestamptz,
    CHECK ((state IN ('ready', 'retry_wait')) = (next_attempt_at IS NOT NULL))
);

CREATE TABLE case_ledger.notification_fixture_receipts (
    event_id uuid PRIMARY KEY REFERENCES case_ledger.notification_jobs(event_id),
    case_id uuid NOT NULL UNIQUE REFERENCES case_ledger.cases(id),
    recipient_ref text NOT NULL,
    received_at timestamptz NOT NULL
);

CREATE TABLE case_ledger.notification_attempts (
    event_id uuid NOT NULL REFERENCES case_ledger.notification_jobs(event_id),
    attempt smallint NOT NULL CHECK (attempt BETWEEN 1 AND 4),
    outcome text NOT NULL CHECK (outcome IN ('delivered', 'unavailable', 'lost_ack')),
    attempted_at timestamptz NOT NULL,
    PRIMARY KEY (event_id, attempt)
);

CREATE TRIGGER notification_attempts_append_only
BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.notification_attempts
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE TABLE case_ledger.notification_escalations (
    event_id uuid PRIMARY KEY REFERENCES case_ledger.notification_jobs(event_id),
    escalated_at timestamptz NOT NULL
);

CREATE TABLE case_ledger.notification_recoveries (
    event_id uuid PRIMARY KEY REFERENCES case_ledger.notification_jobs(event_id),
    command_id uuid NOT NULL,
    operator_ref text NOT NULL,
    reason text NOT NULL CHECK (reason IN ('provider_restored', 'confirm_receipt')),
    recorded_at timestamptz NOT NULL
);

CREATE TRIGGER notification_fixture_receipts_append_only
BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.notification_fixture_receipts
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE TRIGGER notification_escalations_append_only
BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.notification_escalations
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE TRIGGER notification_recoveries_append_only
BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.notification_recoveries
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE FUNCTION case_ledger.process_notification(p jsonb) RETURNS jsonb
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
    LEFT JOIN case_ledger.notification_jobs j ON j.case_id = v.case_id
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

    INSERT INTO case_ledger.notification_jobs (event_id, case_id, state, attempts, next_attempt_at)
    VALUES (selected.event_id, selected.case_id, 'ready', 0, clock_timestamp())
    ON CONFLICT (case_id) DO NOTHING;

    -- The outbox row lock scopes worker concurrency. Recheck the job after
    -- the lock because the scheduler may have read an earlier snapshot.
    SELECT j.* INTO job FROM case_ledger.notification_jobs j WHERE j.case_id = selected.case_id;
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

CREATE FUNCTION case_ledger.list_notification_dead_letters(p jsonb) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    SELECT COALESCE(jsonb_agg(jsonb_build_object('event_id', entry.event_id,
        'attempts', entry.attempts) ORDER BY entry.event_id), '[]'::jsonb)
    FROM (
        SELECT j.event_id, j.attempts FROM case_ledger.notification_jobs j
        WHERE j.state = 'dead_letter'
            AND EXISTS (
                SELECT 1 FROM case_ledger.notification_events v WHERE v.event_id = j.event_id
            )
            AND (p ->> 'after' IS NULL OR j.event_id > (p ->> 'after')::uuid)
        ORDER BY j.event_id LIMIT 50
    ) entry;
$$;

CREATE FUNCTION case_ledger.recover_notification(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    requested_event uuid := (p ->> 'event_id')::uuid;
    requested_command uuid := (p ->> 'command_id')::uuid;
    requested_reason text := p ->> 'reason';
    prior case_ledger.notification_recoveries%ROWTYPE;
    recorded_at timestamptz;
BEGIN
    IF requested_event IS NULL OR requested_command IS NULL OR requested_reason IS NULL
        OR requested_reason NOT IN ('provider_restored', 'confirm_receipt') THEN
        RAISE EXCEPTION 'Invalid notification recovery input' USING ERRCODE = '22023';
    END IF;

    -- Serialise with workers and reauthorise the event before reading a prior recovery.
    PERFORM e.event_id FROM case_ledger.outbox e
    JOIN case_ledger.notification_events v ON v.event_id = e.event_id
    WHERE e.event_id = requested_event FOR UPDATE OF e;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Notification not found' USING ERRCODE = 'HC004';
    END IF;

    SELECT r.* INTO prior FROM case_ledger.notification_recoveries r WHERE r.event_id = requested_event;
    IF FOUND THEN
        IF prior.command_id <> requested_command THEN
            RAISE EXCEPTION 'Notification recovery limit reached' USING ERRCODE = 'HC007';
        ELSIF prior.reason <> requested_reason THEN
            RAISE EXCEPTION 'Notification recovery command conflicts' USING ERRCODE = 'HC001';
        END IF;
        RETURN jsonb_build_object('state', 'scheduled', 'event_id', requested_event);
    END IF;

    recorded_at := clock_timestamp();
    UPDATE case_ledger.notification_jobs
    SET state = 'ready', next_attempt_at = recorded_at
    WHERE event_id = requested_event AND state = 'dead_letter' AND attempts = 3;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'Notification is not recoverable' USING ERRCODE = 'HC007';
    END IF;

    INSERT INTO case_ledger.notification_recoveries
        (event_id, command_id, operator_ref, reason, recorded_at)
    VALUES (requested_event, requested_command, 'synthetic-notification-admin', requested_reason, recorded_at);
    RETURN jsonb_build_object('state', 'scheduled', 'event_id', requested_event);
END;
$$;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'helpconnect_notification_worker') THEN
        CREATE ROLE helpconnect_notification_worker NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'helpconnect_notification_admin') THEN
        CREATE ROLE helpconnect_notification_admin NOLOGIN;
    END IF;
END;
$$;

REVOKE ALL ON FUNCTION case_ledger.process_notification(jsonb) FROM PUBLIC;
GRANT USAGE ON SCHEMA case_ledger TO helpconnect_notification_worker;
GRANT EXECUTE ON FUNCTION case_ledger.process_notification(jsonb) TO helpconnect_notification_worker;
REVOKE ALL ON FUNCTION case_ledger.list_notification_dead_letters(jsonb) FROM PUBLIC;
REVOKE ALL ON FUNCTION case_ledger.recover_notification(jsonb) FROM PUBLIC;
GRANT USAGE ON SCHEMA case_ledger TO helpconnect_notification_admin;
GRANT EXECUTE ON FUNCTION case_ledger.list_notification_dead_letters(jsonb),
    case_ledger.recover_notification(jsonb) TO helpconnect_notification_admin;

COMMIT;
