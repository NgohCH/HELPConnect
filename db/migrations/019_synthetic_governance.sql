-- SC-24. An administrator explicitly enrols a disposable case-linked record.
-- The API role can only invoke the command; it cannot enrol records or alter holds.
BEGIN;
CREATE TABLE IF NOT EXISTS case_ledger.synthetic_retention_records (
    case_id uuid PRIMARY KEY REFERENCES case_ledger.cases,
    operator_ref text NOT NULL CHECK (operator_ref = 'synthetic-osc-agent'),
    purpose text NOT NULL CHECK (purpose = 'synthetic-record-review'),
    payload text CHECK (payload LIKE 'synthetic-%'),
    dispose_after timestamptz NOT NULL,
    legal_hold boolean NOT NULL DEFAULT false,
    enabled boolean NOT NULL DEFAULT true,
    disposed_at timestamptz,
    CHECK ((disposed_at IS NULL) = (payload IS NOT NULL))
);
CREATE TABLE IF NOT EXISTS case_ledger.synthetic_exports (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    case_id uuid NOT NULL REFERENCES case_ledger.synthetic_retention_records,
    actor_ref text NOT NULL,
    purpose text NOT NULL,
    request_key text NOT NULL,
    expires_at timestamptz NOT NULL,
    expiry_observed boolean NOT NULL DEFAULT false,
    UNIQUE (case_id, actor_ref, request_key)
);
CREATE TABLE IF NOT EXISTS case_ledger.synthetic_governance_audit (
    case_id uuid NOT NULL REFERENCES case_ledger.synthetic_retention_records,
    export_id uuid REFERENCES case_ledger.synthetic_exports,
    actor_ref text NOT NULL,
    purpose text NOT NULL,
    action text NOT NULL,
    occurred_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

-- Reapplying this migration upgrades the original local 019 schema. Legacy
-- receipts have no proven content fingerprint and cannot serve a payload.
ALTER TABLE case_ledger.synthetic_exports ADD COLUMN IF NOT EXISTS payload_digest bytea;
ALTER TABLE case_ledger.synthetic_governance_audit ADD COLUMN IF NOT EXISTS audit_id uuid
    NOT NULL DEFAULT gen_random_uuid();
CREATE UNIQUE INDEX IF NOT EXISTS synthetic_governance_audit_id
    ON case_ledger.synthetic_governance_audit(audit_id);
CREATE INDEX IF NOT EXISTS synthetic_exports_pending_expiry
    ON case_ledger.synthetic_exports(expires_at, id) WHERE NOT expiry_observed;

CREATE OR REPLACE FUNCTION case_ledger.record_synthetic_governance_event(
    target_case uuid, target_export uuid, actor text, authorised_purpose text, event text
) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    event_id uuid := gen_random_uuid();
BEGIN
    INSERT INTO case_ledger.synthetic_governance_audit
        (audit_id, case_id, export_id, actor_ref, purpose, action)
        VALUES(event_id, target_case, target_export, actor, authorised_purpose, event);
    PERFORM FROM case_ledger.synthetic_governance_audit WHERE audit_id = event_id
        AND case_id = target_case AND export_id IS NOT DISTINCT FROM target_export
        AND actor_ref = actor AND purpose = authorised_purpose AND action = event;
    IF NOT FOUND THEN RAISE EXCEPTION 'Governance audit unavailable'; END IF;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.record_synthetic_governance_event(uuid,uuid,text,text,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION case_ledger.observe_synthetic_export_expiry(
    receipt case_ledger.synthetic_exports, observer text
) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
    UPDATE case_ledger.synthetic_exports SET expiry_observed = true
        WHERE id = receipt.id AND NOT expiry_observed;
    IF FOUND THEN
        PERFORM case_ledger.record_synthetic_governance_event(
            receipt.case_id, receipt.id, observer, receipt.purpose, 'expired');
    END IF;
    PERFORM FROM case_ledger.synthetic_exports WHERE id = receipt.id AND expiry_observed;
    IF NOT FOUND THEN RAISE EXCEPTION 'Expiry update unavailable'; END IF;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.observe_synthetic_export_expiry(case_ledger.synthetic_exports,text) FROM PUBLIC;

CREATE OR REPLACE FUNCTION case_ledger.synthetic_governance(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    record case_ledger.synthetic_retention_records%ROWTYPE;
    receipt case_ledger.synthetic_exports%ROWTYPE;
    operation text := p->>'action';
    moment timestamptz;
    observed integer := 0;
BEGIN
    IF operation = 'observe_expiry' THEN
        IF p->>'role' IS DISTINCT FROM 'supervisor'
            OR p->>'actor' IS DISTINCT FROM 'synthetic-osc-supervisor' THEN RETURN NULL; END IF;
        FOR receipt IN SELECT e.* FROM case_ledger.synthetic_exports e
            WHERE NOT e.expiry_observed AND e.expires_at <= statement_timestamp()
            ORDER BY e.expires_at, e.id LIMIT 32 FOR UPDATE SKIP LOCKED
        LOOP
            PERFORM case_ledger.observe_synthetic_export_expiry(receipt, p->>'actor');
            observed := observed + 1;
        END LOOP;
        RETURN jsonb_build_object('recorded', observed);
    END IF;
    IF p->>'role' IS DISTINCT FROM 'agent' THEN RETURN NULL; END IF;
    SELECT r.* INTO record FROM case_ledger.synthetic_retention_records r
      JOIN case_ledger.cases c ON c.id = r.case_id
      WHERE r.case_id = (p->>'case_id')::uuid AND r.enabled
        AND r.operator_ref = p->>'actor' AND r.purpose = p->>'purpose'
        AND c.data_classification = 'internal' AND c.osc_owner_ref = 'synthetic-osc-queue'
      FOR UPDATE OF r FOR SHARE OF c;
    IF NOT FOUND THEN RETURN NULL; END IF;
    moment := clock_timestamp();
    IF operation = 'dispose' THEN
        IF record.disposed_at IS NULL THEN
            IF record.legal_hold OR record.dispose_after > moment THEN RETURN NULL; END IF;
            UPDATE case_ledger.synthetic_retention_records
               SET payload = NULL, disposed_at = moment WHERE case_id = record.case_id;
            PERFORM FROM case_ledger.synthetic_retention_records
                WHERE case_id = record.case_id AND payload IS NULL AND disposed_at = moment;
            IF NOT FOUND THEN RAISE EXCEPTION 'Disposal update unavailable'; END IF;
            PERFORM case_ledger.record_synthetic_governance_event(
                record.case_id, NULL, record.operator_ref, record.purpose, 'disposed');
        END IF;
        RETURN jsonb_build_object('disposed', true);
    END IF;
    IF record.disposed_at IS NOT NULL THEN RETURN NULL; END IF;
    IF operation = 'create' THEN
        INSERT INTO case_ledger.synthetic_exports(case_id,actor_ref,purpose,request_key,expires_at,payload_digest)
            VALUES(record.case_id,record.operator_ref,record.purpose,p->>'key',moment + interval '15 minutes',
                   sha256(convert_to(record.payload, 'UTF8')))
            ON CONFLICT (case_id,actor_ref,request_key) DO NOTHING RETURNING * INTO receipt;
        IF FOUND THEN
            PERFORM case_ledger.record_synthetic_governance_event(
                record.case_id, receipt.id, record.operator_ref, record.purpose, 'created');
        ELSE
            SELECT * INTO STRICT receipt FROM case_ledger.synthetic_exports
             WHERE case_id = record.case_id AND actor_ref = record.operator_ref AND request_key = p->>'key';
        END IF;
    ELSIF operation = 'download' THEN
        SELECT * INTO receipt FROM case_ledger.synthetic_exports WHERE id = (p->>'export_id')::uuid
            AND case_id = record.case_id AND actor_ref = record.operator_ref AND purpose = record.purpose;
        IF NOT FOUND THEN RETURN NULL; END IF;
    ELSE
        RETURN NULL;
    END IF;
    IF moment >= receipt.expires_at THEN
        IF NOT receipt.expiry_observed THEN
            PERFORM case_ledger.observe_synthetic_export_expiry(receipt, record.operator_ref);
        END IF;
        RETURN jsonb_build_object('expired',true);
    END IF;
    IF receipt.payload_digest IS DISTINCT FROM sha256(convert_to(record.payload, 'UTF8')) THEN
        RETURN NULL;
    END IF;
    IF operation = 'create' THEN
        RETURN jsonb_build_object('id',receipt.id,'expires_at',receipt.expires_at);
    END IF;
    PERFORM case_ledger.record_synthetic_governance_event(
        record.case_id, receipt.id, record.operator_ref, record.purpose, 'downloaded');
    RETURN jsonb_build_object('record',record.payload);
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.synthetic_governance(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.synthetic_governance(jsonb) TO helpconnect_case_api;
COMMIT;
