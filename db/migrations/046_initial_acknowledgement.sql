BEGIN;

CREATE TABLE case_ledger.receipt_template (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    body text NOT NULL CHECK (position('{reference}' in body) > 0 AND position('{next_step}' in body) > 0
        AND octet_length(replace(replace(body, '{reference}', repeat('0', 36)), '{next_step}',
            'OSC will review your case and send the next update here.')) <= 4000)
);
INSERT INTO case_ledger.receipt_template (body)
VALUES ('We received your request. Your reference is {reference}. {next_step}');

ALTER TABLE case_ledger.case_messages DROP CONSTRAINT case_messages_kind_check;
ALTER TABLE case_ledger.case_messages ADD CONSTRAINT case_messages_kind_check CHECK (
    kind IN ('reply','internal_note','request_information','propose_resolution','confirm','dispute')
    OR (kind = 'acknowledgement' AND author_role = 'system' AND actor_ref = 'receipt-service')
);
CREATE UNIQUE INDEX one_initial_acknowledgement ON case_ledger.case_messages(case_id)
    WHERE kind = 'acknowledgement';

CREATE FUNCTION case_ledger.record_initial_acknowledgement() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    template_text text;
    message uuid;
BEGIN
    SELECT body INTO STRICT template_text FROM case_ledger.receipt_template WHERE singleton;
    INSERT INTO case_ledger.case_messages (
        case_id, actor_ref, author_role, command_key, kind, body, recorded_at
    ) VALUES (
        NEW.case_id, 'receipt-service', 'system', NEW.id::text,
        'acknowledgement', replace(replace(template_text, '{reference}', NEW.case_id::text),
            '{next_step}', 'OSC will review your case and send the next update here.'), NEW.occurred_at
    ) RETURNING message_id INTO STRICT message;
    RETURN NEW;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.record_initial_acknowledgement() FROM PUBLIC;
-- The acceptance event already owns delivery. Persist its rendered conversation copy
-- in that transaction so retries cannot create a second message or delivery.
CREATE TRIGGER render_initial_acknowledgement AFTER INSERT ON case_ledger.audit
    FOR EACH ROW WHEN (NEW.reason = 'case accepted' AND NEW.new_status = 'NEW' AND NEW.previous_status IS NULL)
    EXECUTE FUNCTION case_ledger.record_initial_acknowledgement();
COMMIT;
