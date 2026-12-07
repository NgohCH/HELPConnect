BEGIN;

-- Both relations are private. A fixture operator grants purpose-specific
-- permission separately from the event, using a synthetic Registry Person ID.
CREATE TABLE case_ledger.survey_followup_permissions (
    feedback_ref text PRIMARY KEY CHECK (feedback_ref ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$'),
    person_ref text NOT NULL CHECK (person_ref ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$'),
    expires_at timestamptz NOT NULL,
    revoked_at timestamptz
);

CREATE TABLE case_ledger.survey_referral_receipts (
    event_id uuid PRIMARY KEY,
    feedback_ref text NOT NULL UNIQUE REFERENCES case_ledger.survey_followup_permissions (feedback_ref),
    event_digest text NOT NULL CHECK (event_digest ~ '^[0-9a-f]{64}$'),
    case_id uuid NOT NULL UNIQUE REFERENCES case_ledger.cases (id),
    correlation_id uuid NOT NULL,
    accepted_at timestamptz NOT NULL DEFAULT statement_timestamp()
);

CREATE TRIGGER survey_referral_append_only
BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.survey_referral_receipts
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE FUNCTION case_ledger.accept_survey_referral(p jsonb) RETURNS uuid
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

    -- Any of the ledger or receipt writes may have waited past expiry.
    IF permission.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'Synthetic survey referral is not permitted' USING ERRCODE = 'HC003';
    END IF;

    RETURN accepted_case;
END;
$$;

REVOKE ALL ON FUNCTION case_ledger.accept_survey_referral(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.accept_survey_referral(jsonb) TO helpconnect_case_api;

COMMIT;
