BEGIN;
CREATE TABLE case_ledger.service_policy_versions(
    service text NOT NULL, version integer NOT NULL, policy jsonb NOT NULL,
    actor_ref text NOT NULL, command_key text NOT NULL, command jsonb NOT NULL,
    published_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(service,version), UNIQUE(service,actor_ref,command_key)
);
CREATE TABLE case_ledger.case_service_policy(
    case_id uuid PRIMARY KEY REFERENCES case_ledger.cases,service text NOT NULL,version integer NOT NULL,
    FOREIGN KEY(service,version) REFERENCES case_ledger.service_policy_versions
);
CREATE TRIGGER immutable_service_policy BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.service_policy_versions
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE VIEW case_ledger.current_service_policies AS
SELECT DISTINCT ON (service) service,version,policy FROM case_ledger.service_policy_versions
ORDER BY service,version DESC;

CREATE FUNCTION case_ledger.service_settings(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    service_id text := p->>'service';
    cmd jsonb := p->'command';
    previous case_ledger.service_policy_versions%ROWTYPE;
    actual integer;
    policy_doc jsonb;
BEGIN
    IF p->>'action'='catalogue' THEN
        RETURN (SELECT coalesce(jsonb_object_agg(service,policy->'label'),'{}') FROM case_ledger.current_service_policies);
    ELSIF p->>'action'='knowledge' THEN
        RETURN (SELECT coalesce(jsonb_agg(article-'audience'),'[]') FROM case_ledger.current_service_policies s
            CROSS JOIN LATERAL jsonb_array_elements(s.policy->'knowledge') article
            WHERE s.service=service_id AND article->>'audience'=p->>'role'
            AND strpos(lower(article->>'title'||' '||(article->>'text')), lower(coalesce(p->>'query','')))>0);
    END IF;
    IF p->>'role' IS DISTINCT FROM 'service-admin' OR p->>'actor' IS DISTINCT FROM 'synthetic-service-admin'
       THEN RAISE EXCEPTION 'Outside administrative scope' USING ERRCODE='HC003'; END IF;
    IF p->>'action'='list' THEN
        RETURN (SELECT coalesce(jsonb_agg(to_jsonb(s) ORDER BY service),'[]') FROM case_ledger.current_service_policies s);
    ELSIF p->>'action'='history' THEN
        RETURN (SELECT coalesce(jsonb_agg(jsonb_build_object('version',version,'policy',policy,'actor',actor_ref,
            'published_at',published_at) ORDER BY version DESC),'[]') FROM case_ledger.service_policy_versions WHERE service=service_id);
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('publish-service:'||service_id,0));
    SELECT * INTO previous FROM case_ledger.service_policy_versions WHERE service=service_id
        AND actor_ref=p->>'actor' AND command_key=p->>'key';
    IF FOUND THEN
        IF previous.command <> cmd THEN RAISE EXCEPTION 'Conflicting command' USING ERRCODE='HC001'; END IF;
        RETURN jsonb_build_object('service',service_id,'version',previous.version);
    END IF;
    SELECT coalesce(max(version),0) INTO actual FROM case_ledger.service_policy_versions WHERE service=service_id;
    IF actual IS DISTINCT FROM (cmd->>'expected_version')::integer THEN
        RAISE EXCEPTION 'Stale service version' USING ERRCODE='HC005';
    END IF;
    IF cmd ? 'restore_version' THEN
        SELECT policy INTO STRICT policy_doc FROM case_ledger.service_policy_versions
            WHERE service=service_id AND version=(cmd->>'restore_version')::integer;
    ELSE policy_doc := cmd->'policy'; END IF;
    INSERT INTO case_ledger.service_policy_versions(service,version,policy,actor_ref,command_key,command)
        VALUES(service_id,actual+1,policy_doc,p->>'actor',p->>'key',cmd);
    IF NOT FOUND THEN RAISE EXCEPTION 'Missing policy version'; END IF;
    RETURN jsonb_build_object('service',service_id,'version',actual+1);
END;
$$;

CREATE FUNCTION case_ledger.submit_configured_intake(p jsonb) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    service_id text := p#>>'{submission,category}';
    active case_ledger.current_service_policies%ROWTYPE;
    receipt uuid;
    prior case_ledger.cases%ROWTYPE;
BEGIN
    PERFORM pg_advisory_xact_lock_shared(hashtextextended('publish-service:'||service_id,0));
    SELECT * INTO active FROM case_ledger.current_service_policies WHERE service=service_id;
    IF active.version IS NULL AND service_id NOT IN ('general','access','grievance') THEN
        RAISE EXCEPTION 'Unknown service' USING ERRCODE='HC002';
    END IF;
    PERFORM case_ledger.intake_attempt_lock(p);
    prior := case_ledger.find_intake_receipt(p);
    receipt := case_ledger.submit_intake_attempt(p);
    IF active.version IS NOT NULL AND prior.id IS NULL THEN
        INSERT INTO case_ledger.case_service_policy VALUES(receipt,service_id,active.version);
        IF NOT FOUND THEN RAISE EXCEPTION 'Missing case service policy'; END IF;
    END IF;
    RETURN receipt;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.service_settings(jsonb),case_ledger.submit_configured_intake(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.service_settings(jsonb),case_ledger.submit_configured_intake(jsonb) TO helpconnect_case_api;
CREATE TABLE case_ledger.service_admin_actions(
    actor_ref text NOT NULL, action text NOT NULL, command_key text NOT NULL,
    command jsonb NOT NULL, result jsonb NOT NULL, recorded_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(actor_ref,action,command_key)
);
CREATE TRIGGER immutable_service_actions BEFORE UPDATE OR DELETE OR TRUNCATE ON case_ledger.service_admin_actions
FOR EACH STATEMENT EXECUTE FUNCTION case_ledger.reject_audit_change();

CREATE FUNCTION case_ledger.admin_service_action(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    action_name text := p->>'action';
    cmd jsonb := p->'command';
    prior case_ledger.service_admin_actions%ROWTYPE;
    result jsonb;
BEGIN
    IF p->>'role' IS DISTINCT FROM 'service-admin' OR p->>'actor' IS DISTINCT FROM 'synthetic-service-admin'
        THEN RAISE EXCEPTION 'Outside scope' USING ERRCODE='HC003'; END IF;
    IF action_name='rules' THEN
        RETURN (SELECT jsonb_object_agg(kind,enabled) FROM case_ledger.service_notification_rules);
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(action_name || ':' || (p->>'key'),0));
    SELECT * INTO prior FROM case_ledger.service_admin_actions WHERE actor_ref=p->>'actor'
        AND action=action_name AND command_key=p->>'key';
    IF FOUND THEN
        IF prior.command<>cmd THEN RAISE EXCEPTION 'Conflicting command' USING ERRCODE='HC001'; END IF;
        RETURN prior.result;
    END IF;
    IF action_name='notice' THEN
        INSERT INTO case_ledger.intake_notices(title,message,requester_ref,action_category,starts_at,ends_at)
        VALUES(cmd->>'title',cmd->>'message',cmd->>'requester',cmd->>'category',(cmd->>'starts_at')::timestamptz,
            (cmd->>'ends_at')::timestamptz) RETURNING jsonb_build_object('id',id) INTO STRICT result;
    ELSIF action_name='rule' THEN
        UPDATE case_ledger.service_notification_rules SET enabled=(cmd->>'enabled')::boolean WHERE kind=cmd->>'kind'
            RETURNING jsonb_build_object('kind',kind,'enabled',enabled) INTO result;
        IF NOT FOUND THEN RAISE EXCEPTION 'Unknown rule' USING ERRCODE='HC004'; END IF;
    ELSE RAISE EXCEPTION 'Unknown command'; END IF;
    INSERT INTO case_ledger.service_admin_actions(actor_ref,action,command_key,command,result)
        VALUES(p->>'actor',action_name,p->>'key',cmd,result);
    IF NOT FOUND THEN RAISE EXCEPTION 'Missing administration audit'; END IF;
    RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.admin_service_action(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.admin_service_action(jsonb) TO helpconnect_case_api;
COMMIT;
