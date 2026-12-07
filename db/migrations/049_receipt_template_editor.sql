BEGIN;

ALTER TABLE case_ledger.receipt_template ADD COLUMN version integer NOT NULL DEFAULT 1 CHECK (version > 0);

CREATE FUNCTION case_ledger.admin_receipt_template(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
    current_template case_ledger.receipt_template%ROWTYPE;
    prior case_ledger.service_admin_actions%ROWTYPE;
    cmd jsonb := p->'command';
    saved jsonb;
BEGIN
    IF p->>'role' IS DISTINCT FROM 'service-admin' OR p->>'actor' IS DISTINCT FROM 'synthetic-service-admin' THEN
        RAISE EXCEPTION 'Outside scope' USING ERRCODE = 'HC003';
    END IF;
    IF cmd IS NULL THEN
        SELECT * INTO STRICT current_template FROM case_ledger.receipt_template WHERE singleton;
        RETURN jsonb_build_object('body', current_template.body, 'version', current_template.version);
    END IF;

    SELECT * INTO STRICT current_template FROM case_ledger.receipt_template WHERE singleton FOR UPDATE;
    SELECT * INTO prior FROM case_ledger.service_admin_actions WHERE actor_ref = p->>'actor'
        AND action = 'receipt-template' AND command_key = p->>'key';
    IF FOUND THEN
        IF prior.command IS DISTINCT FROM cmd THEN
            RAISE EXCEPTION 'Conflicting template edit' USING ERRCODE = 'HC001';
        END IF;
        RETURN prior.result;
    END IF;
    IF current_template.version IS DISTINCT FROM (cmd->>'expected_version')::integer THEN
        RAISE EXCEPTION 'Stale template version' USING ERRCODE = 'HC005';
    END IF;
    BEGIN
        UPDATE case_ledger.receipt_template SET body = cmd->>'body', version = version + 1
            WHERE singleton RETURNING jsonb_build_object('body', body, 'version', version) INTO STRICT saved;
    EXCEPTION WHEN check_violation THEN
        RETURN NULL;
    END;
    INSERT INTO case_ledger.service_admin_actions(actor_ref, action, command_key, command, result)
        VALUES (p->>'actor', 'receipt-template', p->>'key', cmd, saved)
        RETURNING * INTO STRICT prior;
    RETURN saved;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.admin_receipt_template(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.admin_receipt_template(jsonb) TO helpconnect_case_api;
COMMIT;
