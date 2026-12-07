BEGIN;

CREATE OR REPLACE FUNCTION case_ledger.local_workflow_scope(p jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    department text := p #>> '{request,department}';
    action text := p #>> '{request,action}';
    primary_actor text := 'synthetic-department-' || department;
    relief_actor text := 'synthetic-relief:' || department;
    enrolled boolean;
    delegated boolean;
BEGIN
    IF p->>'department_workspace'='1' THEN
        -- Serialise this history check with all workflow writers, including older clients.
        PERFORM FROM case_ledger.cases c JOIN case_ledger.local_workflows w ON w.case_id=c.id
        WHERE c.id=(p->>'id')::uuid AND w.policy->>'department_workspace'='1'
            AND c.data_classification='internal' AND c.osc_owner_ref='synthetic-osc-queue'
        FOR UPDATE OF c;
        IF NOT FOUND OR EXISTS (
            SELECT FROM case_ledger.local_workflow_actions a WHERE a.case_id=(p->>'id')::uuid
              AND a.outcome->'contract' IS DISTINCT FROM
                  CASE WHEN a.request->>'action'='connector_result' THEN '3'::jsonb ELSE '4'::jsonb END
        ) THEN
            RETURN false;
        END IF;
    END IF;
    IF department IS NULL OR department IS DISTINCT FROM p->>'role'
        OR p->>'role' IN ('agent','supervisor','connector','delegate','requester') THEN
        RETURN case_ledger.local_workflow_scope_v005(p);
    END IF;
    IF p->>'actor' IS NULL OR action IS NULL OR department !~ '^[a-z][a-z0-9-]{0,31}$' OR p->>'actor' NOT IN (primary_actor,relief_actor)
        OR action NOT IN ('start','complete','reject','workspace','delegate','return','wait','resume_task','escalate_task') THEN
        RETURN false;
    END IF;
    IF NOT p ? 'id' THEN
        -- Audit corroboration checks the recorded actor, not today's duty assignment.
        RETURN true;
    END IF;
    SELECT w.policy->>'department_workspace' = '1' INTO enrolled
    FROM case_ledger.cases c JOIN case_ledger.local_workflows w ON w.case_id=c.id
    WHERE c.id=(p->>'id')::uuid AND c.osc_owner_ref='synthetic-osc-queue'
      AND c.data_classification='internal' AND w.policy->'tasks' ? department
    FOR UPDATE OF c;
    IF enrolled IS DISTINCT FROM true THEN
        RETURN case_ledger.local_workflow_scope_v005(p);
    END IF;
    IF p->>'department_workspace'='1' AND action IN ('delegate','return') AND EXISTS (
        SELECT FROM case_ledger.local_workflow_actions
        WHERE case_id=(p->>'id')::uuid AND actor_ref=p->>'actor' AND idempotency_key=p->>'key'
          AND request->>'department'=department AND request->>'action' IN ('delegate','return')
    ) THEN
        RETURN true;
    END IF;
    SELECT a.request->>'action' = 'delegate' INTO delegated FROM case_ledger.local_workflow_actions a
    WHERE a.case_id=(p->>'id')::uuid AND (
        (a.request->>'department'=department AND a.request->>'action' IN ('delegate','return'))
        OR a.request->>'target'='reopened'
    ) ORDER BY a.version DESC LIMIT 1;
    IF p->>'department_workspace'='1' AND p#>'{request,takeover}'='true'::jsonb THEN
        RETURN (action='delegate' AND p->>'actor'=relief_actor)
            OR (action='return' AND p->>'actor'=primary_actor);
    END IF;
    IF action='workspace' AND (p->>'actor'=primary_actor OR p->>'team_cover'='1') THEN
        RETURN true;
    END IF;
    RETURN p->>'actor' = CASE WHEN coalesce(delegated,false) THEN relief_actor ELSE primary_actor END;
END;
$$;

CREATE FUNCTION case_ledger.append_department_handoff(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    result jsonb;
    correlation uuid := (p->>'correlation')::uuid;
BEGIN
    IF p->>'department_workspace' IS DISTINCT FROM '1'
        OR coalesce(p#>>'{request,action}','') NOT IN ('delegate','return')
        OR p->'report_insert' IS DISTINCT FROM 'true'::jsonb THEN RETURN NULL; END IF;
    result := case_ledger.append_local_workflow(p);
    IF result->'inserted' = 'true'::jsonb AND (
        SELECT count(*) FROM case_ledger.local_workflow_actions w
        JOIN case_ledger.cases c ON c.id=w.case_id AND c.version=w.version
        JOIN case_ledger.audit a ON a.case_id=w.case_id AND a.correlation_id=correlation
            AND a.actor_ref=w.actor_ref AND a.acting_role=p->>'role' AND a.occurred_at=w.occurred_at
            AND a.source_system=c.source_system AND a.previous_version=w.version-1 AND a.new_version=w.version
            AND a.previous_status=a.new_status AND a.reason=w.request->>'reason'
        JOIN case_ledger.outbox e ON e.subject_ref=w.case_id AND e.correlation_id=correlation
            AND e.event_type='case.workflow_updated' AND e.schema_version='1.0'
            AND e.occurred_at=w.occurred_at AND e.data_classification=c.data_classification
            AND e.source_system=c.source_system AND e.payload=jsonb_build_object('version',w.version)
        WHERE w.case_id=(p->>'id')::uuid AND w.actor_ref=p->>'actor' AND w.idempotency_key=p->>'key'
          AND w.request=p->'request'
    ) <> 1 THEN
        RAISE EXCEPTION 'Incomplete department handoff receipt';
    END IF;
    RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.append_department_handoff(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.append_department_handoff(jsonb) TO helpconnect_case_api;

COMMIT;
