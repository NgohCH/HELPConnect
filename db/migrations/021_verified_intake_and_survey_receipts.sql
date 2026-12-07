BEGIN;

-- Pin the shared predicate before installing either acknowledgement boundary.
SELECT 'case_ledger.has_acceptance_receipt(uuid)'::regprocedure;

CREATE OR REPLACE FUNCTION case_ledger.resolve_intake_attempt(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    accepted case_ledger.cases%ROWTYPE;
BEGIN
    IF p->>'role' IS DISTINCT FROM 'requester' THEN
        RAISE EXCEPTION 'Requester scope required' USING ERRCODE = 'HC003';
    END IF;
    IF (p->>'retire')::boolean THEN
        PERFORM case_ledger.intake_attempt_lock(p);
    END IF;
    accepted := case_ledger.find_intake_receipt(p);
    IF accepted.id IS NOT NULL THEN
        IF case_ledger.has_acceptance_receipt(accepted.id) IS DISTINCT FROM true THEN
            RAISE EXCEPTION 'Incomplete intake acceptance receipt';
        END IF;
        IF accepted.data_classification = 'restricted' THEN
            INSERT INTO case_ledger.audit (case_id, actor_ref, acting_role, source_system, correlation_id,
                previous_status, new_status, policy_version, reason, occurred_at)
            VALUES (accepted.id, p->>'actor', p->>'role', accepted.source_system, (p->>'correlation')::uuid,
                accepted.status, accepted.status, 'synthetic-intake-v1', 'restricted case read',
                statement_timestamp());
        END IF;
        RETURN jsonb_build_object('id', accepted.id);
    END IF;
    IF (p->>'retire')::boolean THEN
        -- A later submit with this key must also take the lock and see this record.
        INSERT INTO case_ledger.retired_intake_attempts VALUES (p->>'actor', p->>'key')
        ON CONFLICT DO NOTHING;
    END IF;
    IF EXISTS (SELECT FROM case_ledger.retired_intake_attempts
            WHERE requester_ref = p->>'actor' AND attempt_key = p->>'key') THEN
        RETURN '{"state":"retired"}'::jsonb;
    END IF;
    RETURN '{"state":"pending"}'::jsonb;
END;
$$;

CREATE OR REPLACE FUNCTION case_ledger.accept_survey_referral(p jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    requested_event uuid := (p ->> 'event_id')::uuid;
    requested_feedback text := p ->> 'feedback_ref';
    requested_correlation uuid := (p ->> 'correlation_id')::uuid;
    requested_digest text := p ->> 'event_digest';
    permission case_ledger.survey_followup_permissions%ROWTYPE;
    receipt case_ledger.survey_referral_receipts%ROWTYPE;
    accepted_case uuid;
BEGIN
    IF requested_event IS NULL OR requested_correlation IS NULL OR
        requested_digest IS NULL OR requested_digest !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'Invalid synthetic survey referral inputs' USING ERRCODE = '22023';
    END IF;

    -- Serialise the event across feedback records and lock the permission so
    -- different events for one feedback cannot both reach case acceptance.
    PERFORM pg_advisory_xact_lock(hashtextextended('survey-referral:' || requested_event::text, 0));
    SELECT * INTO permission
    FROM case_ledger.survey_followup_permissions
    WHERE feedback_ref = requested_feedback
    FOR UPDATE;

    IF NOT FOUND OR permission.person_ref IS DISTINCT FROM p ->> 'person_ref'
        OR permission.revoked_at IS NOT NULL OR permission.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'Synthetic survey referral is not permitted' USING ERRCODE = 'HC003';
    END IF;

    SELECT * INTO receipt FROM case_ledger.survey_referral_receipts
    WHERE event_id = requested_event OR feedback_ref = requested_feedback
    ORDER BY (event_id = requested_event) DESC
    LIMIT 1;

    IF FOUND THEN
        IF permission.expires_at <= clock_timestamp() THEN
            RAISE EXCEPTION 'Synthetic survey referral is not permitted' USING ERRCODE = 'HC003';
        END IF;
        IF receipt.event_id <> requested_event OR receipt.feedback_ref <> requested_feedback
            OR receipt.event_digest <> requested_digest THEN
            RAISE EXCEPTION 'Synthetic survey referral conflicts with an earlier event' USING ERRCODE = 'HC001';
        END IF;
        IF receipt.correlation_id IS DISTINCT FROM requested_correlation
            OR case_ledger.has_acceptance_receipt(receipt.case_id) IS DISTINCT FROM true
            OR NOT EXISTS (
                SELECT FROM case_ledger.cases c
                WHERE c.id = receipt.case_id AND c.source_system = 'survey-platform'
                    AND c.source_context = requested_feedback AND c.idempotency_key = requested_event::text
                    AND c.accepted_by = 'synthetic-survey-provider' AND c.requester_ref = permission.person_ref
                    AND c.route_ref = 'synthetic-survey-referral' AND c.data_classification = 'internal'
            ) THEN
            RAISE EXCEPTION 'Incomplete survey acceptance receipt';
        END IF;
        IF permission.expires_at <= clock_timestamp() THEN
            RAISE EXCEPTION 'Synthetic survey referral is not permitted' USING ERRCODE = 'HC003';
        END IF;
        RETURN receipt.case_id;
    END IF;

    accepted_case := case_ledger.accept_case(
        'synthetic-survey-provider', 'service', permission.person_ref,
        'survey-platform', requested_feedback, requested_event::text,
        '{"text":"Synthetic Survey follow-up requested.","category":"general"}'::jsonb,
        'synthetic-survey-referral', 'internal', requested_correlation
    );

    INSERT INTO case_ledger.survey_referral_receipts
        (event_id, feedback_ref, event_digest, case_id, correlation_id)
    VALUES (requested_event, requested_feedback, requested_digest, accepted_case, requested_correlation);

    IF NOT EXISTS (
        SELECT FROM case_ledger.survey_referral_receipts
        WHERE event_id = requested_event AND feedback_ref = requested_feedback
            AND event_digest = requested_digest AND case_id = accepted_case
            AND correlation_id = requested_correlation
    ) THEN
        RAISE EXCEPTION 'Incomplete survey referral receipt';
    END IF;

    -- Any of the ledger or receipt writes may have waited past expiry.
    IF permission.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'Synthetic survey referral is not permitted' USING ERRCODE = 'HC003';
    END IF;

    RETURN accepted_case;
END;
$$;

COMMIT;
