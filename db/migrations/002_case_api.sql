BEGIN;

CREATE TABLE case_ledger.delegations (
    actor_ref text NOT NULL,
    requester_ref text NOT NULL,
    route_ref text NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    PRIMARY KEY (actor_ref, requester_ref, route_ref)
);

ALTER TABLE case_ledger.cases ADD COLUMN version bigint NOT NULL DEFAULT 1 CHECK (version >= 1);
ALTER TABLE case_ledger.audit ADD COLUMN requester_ref text,
    ADD COLUMN previous_version bigint, ADD COLUMN new_version bigint;

CREATE FUNCTION case_ledger.record_audit_requester() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    SELECT requester_ref, version INTO STRICT NEW.requester_ref, NEW.new_version
    FROM case_ledger.cases WHERE id = NEW.case_id;
    RETURN NEW;
END;
$$;

REVOKE ALL ON FUNCTION case_ledger.record_audit_requester() FROM PUBLIC;
CREATE TRIGGER record_audit_requester BEFORE INSERT ON case_ledger.audit
FOR EACH ROW EXECUTE FUNCTION case_ledger.record_audit_requester();

CREATE FUNCTION case_ledger.submit_case(p jsonb) RETURNS uuid
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    delegation_expiry timestamptz;
    accepted_id uuid;
BEGIN
    IF p->>'role' = 'delegate' THEN
        SELECT expires_at INTO delegation_expiry FROM case_ledger.delegations
        WHERE actor_ref = p->>'actor' AND requester_ref = p->>'requester'
            AND route_ref = p->>'route' AND revoked_at IS NULL AND expires_at > clock_timestamp()
        FOR SHARE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'Delegation required' USING ERRCODE = 'HC003';
        END IF;
    ELSIF p->>'role' IS DISTINCT FROM 'requester' OR p->>'requester' IS DISTINCT FROM p->>'actor' THEN
        RAISE EXCEPTION 'Requester scope required' USING ERRCODE = 'HC003';
    END IF;

    BEGIN
        accepted_id := case_ledger.accept_case(
            p->>'actor', p->>'role', p->>'requester', 'help-connect', 'synthetic-intake',
            p->>'key', p->'submission', p->>'route', p->>'classification', (p->>'correlation')::uuid
        );
    EXCEPTION WHEN SQLSTATE 'HC001' OR SQLSTATE 'HC002' THEN
        IF delegation_expiry <= clock_timestamp() THEN
            RAISE EXCEPTION 'Delegation expired' USING ERRCODE = 'HC003';
        END IF;
        RAISE;
    END;
    IF delegation_expiry <= clock_timestamp() THEN
        RAISE EXCEPTION 'Delegation expired' USING ERRCODE = 'HC003';
    END IF;
    RETURN accepted_id;
END;
$$;

REVOKE ALL ON FUNCTION case_ledger.submit_case(jsonb) FROM PUBLIC;

CREATE TABLE case_ledger.attachments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    case_id uuid NOT NULL REFERENCES case_ledger.cases (id),
    display_name text NOT NULL,
    cleared boolean NOT NULL DEFAULT false
);

CREATE TABLE case_ledger.withdrawal_delegations (
    case_id uuid NOT NULL REFERENCES case_ledger.cases (id),
    actor_ref text NOT NULL,
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    PRIMARY KEY (case_id, actor_ref)
);

ALTER TABLE case_ledger.cases ADD COLUMN corrected_text text;

CREATE TABLE case_ledger.case_changes (
    case_id uuid NOT NULL REFERENCES case_ledger.cases (id),
    actor_ref text NOT NULL,
    action text NOT NULL CHECK (action IN ('correct', 'withdraw')),
    idempotency_key text NOT NULL,
    content text NOT NULL,
    expected_version bigint NOT NULL,
    resulting_status text NOT NULL,
    resulting_version bigint NOT NULL,
    PRIMARY KEY (case_id, actor_ref, action, idempotency_key)
);

CREATE FUNCTION case_ledger.change_case(p jsonb) RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    target case_ledger.cases%ROWTYPE;
    replay case_ledger.case_changes%ROWTYPE;
    requested_action text := p->>'action';
    expected_version bigint := (p->>'expected_version')::bigint;
    delegation_expiry timestamptz;
    new_status text;
    audit_reason text;
    event_name text;
BEGIN
    IF requested_action IS NULL OR requested_action NOT IN ('correct', 'withdraw') THEN
        RAISE EXCEPTION 'Unknown case action' USING ERRCODE = '22023';
    END IF;
    IF requested_action = 'withdraw' AND p->>'role' = 'delegate' THEN
        SELECT expires_at INTO delegation_expiry FROM case_ledger.withdrawal_delegations
        WHERE case_id = (p->>'id')::uuid AND actor_ref = p->>'actor'
            AND revoked_at IS NULL AND expires_at > clock_timestamp()
        FOR SHARE;
        IF NOT FOUND THEN
            RETURN NULL;
        END IF;
    END IF;
    SELECT * INTO target FROM case_ledger.cases
    WHERE id = (p->>'id')::uuid AND (
        (requester_ref = p->>'actor' AND p->>'role' = 'requester') OR delegation_expiry > clock_timestamp()
    )
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    IF delegation_expiry <= clock_timestamp() THEN
        RETURN NULL;
    END IF;

    SELECT * INTO replay FROM case_ledger.case_changes
    WHERE case_id = target.id AND actor_ref = p->>'actor' AND action = requested_action
        AND idempotency_key = p->>'key';
    IF delegation_expiry <= clock_timestamp() THEN
        RETURN NULL;
    END IF;
    IF FOUND THEN
        IF replay.content IS DISTINCT FROM p->>'content' OR replay.expected_version IS DISTINCT FROM expected_version THEN
            RAISE EXCEPTION 'Case action key already used' USING ERRCODE = 'HC001';
        END IF;
        RETURN jsonb_build_object('id', target.id, 'status', replay.resulting_status, 'version', replay.resulting_version);
    END IF;
    IF target.version IS DISTINCT FROM expected_version THEN
        RAISE EXCEPTION 'Case version changed' USING ERRCODE = 'HC005';
    END IF;

    IF requested_action = 'correct' THEN
        IF target.status <> 'NEW' THEN
            RAISE EXCEPTION 'Case cannot be corrected' USING ERRCODE = 'HC006';
        END IF;
        new_status := target.status;
        audit_reason := 'case description corrected';
        event_name := 'case.corrected';
        UPDATE case_ledger.cases SET corrected_text = p->>'content', version = version + 1 WHERE id = target.id;
    ELSE
        IF target.status NOT IN ('NEW', 'TRIAGED', 'ASSIGNED', 'IN_PROGRESS', 'WAITING_USER',
                'WAITING_DEPARTMENT', 'WAITING_VENDOR', 'ESCALATED', 'RESOLVED', 'PENDING_CONFIRMATION') THEN
            RAISE EXCEPTION 'Case cannot be withdrawn' USING ERRCODE = 'HC006';
        END IF;
        new_status := 'WITHDRAWN';
        audit_reason := p->>'content';
        event_name := 'case.withdrawn';
        UPDATE case_ledger.cases SET status = new_status, version = version + 1 WHERE id = target.id;
    END IF;

    INSERT INTO case_ledger.case_changes (case_id, actor_ref, action, idempotency_key, content,
            expected_version, resulting_status, resulting_version)
    VALUES (target.id, p->>'actor', requested_action, p->>'key', p->>'content', expected_version, new_status, target.version + 1);
    INSERT INTO case_ledger.audit (case_id, actor_ref, acting_role, source_system, correlation_id,
            previous_status, new_status, policy_version, reason, occurred_at, previous_version)
    VALUES (target.id, p->>'actor', p->>'role', target.source_system, (p->>'correlation')::uuid,
            target.status, new_status, 'synthetic-case-api-v1', audit_reason, statement_timestamp(), target.version);
    INSERT INTO case_ledger.outbox (subject_ref, event_type, schema_version, source_system,
            correlation_id, data_classification, payload, occurred_at)
    VALUES (target.id, event_name, '1.0', target.source_system, (p->>'correlation')::uuid,
            target.data_classification, '{}'::jsonb, statement_timestamp());
    IF delegation_expiry <= clock_timestamp() THEN
        RAISE EXCEPTION 'Case scope changed' USING ERRCODE = 'HC004';
    END IF;
    RETURN jsonb_build_object('id', target.id, 'status', new_status, 'version', target.version + 1);
END;
$$;

REVOKE ALL ON FUNCTION case_ledger.change_case(jsonb) FROM PUBLIC;

CREATE FUNCTION case_ledger.read_cases(p jsonb) RETURNS jsonb
LANGUAGE sql
SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
    WITH visible AS (
        SELECT c.* FROM case_ledger.cases c
        WHERE (
            (p->>'role' = 'requester' AND c.requester_ref = p->>'actor')
            OR (p->>'role' IN ('agent', 'analyst') AND c.data_classification = 'internal'
                AND c.osc_owner_ref = p->>'queue')
        ) AND CASE
            WHEN p->>'projection' = 'search' THEN p->>'query' = ''
                OR strpos(lower(coalesce(c.corrected_text, c.submission->>'text')), lower(p->>'query')) > 0
            WHEN p->>'projection' = 'queue' THEN c.osc_owner_ref = p->>'queue' AND p->>'role' IN ('agent', 'analyst')
            WHEN p->>'projection' = 'drilldown' THEN c.id = (p->>'id')::uuid AND p->>'role' IN ('agent', 'analyst')
            WHEN p->>'projection' IN ('detail', 'attachments', 'attachment')
                THEN c.id = (p->>'id')::uuid AND p->>'role' IN ('requester', 'agent')
            ELSE false
        END
        ORDER BY c.id LIMIT 50
    ), projected AS (
        SELECT c.*, CASE p->>'projection'
            WHEN 'detail' THEN jsonb_build_object('id', c.id, 'status', c.status, 'version', c.version,
                'requester_ref', c.requester_ref, 'text', coalesce(c.corrected_text, c.submission->>'text'))
            WHEN 'attachments' THEN (
                SELECT coalesce(jsonb_agg(jsonb_build_object('id', a.id, 'name', a.display_name) ORDER BY a.id), '[]')
                FROM case_ledger.attachments a WHERE a.case_id = c.id AND a.cleared
            )
            WHEN 'attachment' THEN (
                SELECT jsonb_build_object('id', a.id, 'name', a.display_name)
                FROM case_ledger.attachments a WHERE a.case_id = c.id AND a.cleared
                    AND a.id = (p->>'attachment')::uuid
            )
            ELSE jsonb_build_object('id', c.id, 'status', c.status)
        END AS result FROM visible c
    ), audit_reads AS (
        INSERT INTO case_ledger.audit (case_id, actor_ref, acting_role, source_system, correlation_id,
                previous_status, new_status, policy_version, reason, occurred_at)
        SELECT id, p->>'actor', p->>'role', source_system, (p->>'correlation')::uuid, status,
               status, 'synthetic-case-api-v1', 'restricted case read', statement_timestamp()
        FROM projected WHERE data_classification = 'restricted' AND result IS NOT NULL
    )
    SELECT CASE WHEN p->>'projection' IN ('search', 'queue')
        THEN coalesce((SELECT jsonb_agg(result ORDER BY id) FROM projected), '[]'::jsonb)
        ELSE (SELECT result FROM projected)
    END;
$$;

REVOKE ALL ON FUNCTION case_ledger.read_cases(jsonb) FROM PUBLIC;

-- This no-login role is shared by databases in the disposable fixture cluster.
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'helpconnect_case_api') THEN
        CREATE ROLE helpconnect_case_api NOLOGIN;
    END IF;
END;
$$;

GRANT USAGE ON SCHEMA case_ledger TO helpconnect_case_api;
GRANT EXECUTE ON FUNCTION case_ledger.submit_case(jsonb), case_ledger.change_case(jsonb),
    case_ledger.read_cases(jsonb) TO helpconnect_case_api;

COMMIT;
