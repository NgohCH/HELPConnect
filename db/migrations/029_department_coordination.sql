BEGIN;

-- The original predicate remains available to the ledger for historical writers.
ALTER FUNCTION case_ledger.local_workflow_scope(jsonb) RENAME TO local_workflow_scope_v005;
REVOKE ALL ON FUNCTION case_ledger.local_workflow_scope_v005(jsonb) FROM PUBLIC;
CREATE FUNCTION case_ledger.local_workflow_scope(p jsonb) RETURNS boolean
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
    SELECT a.request->>'action' = 'delegate' INTO delegated FROM case_ledger.local_workflow_actions a
    WHERE a.case_id=(p->>'id')::uuid AND (
        (a.request->>'department'=department AND a.request->>'action' IN ('delegate','return'))
        OR a.request->>'target'='reopened'
    ) ORDER BY a.version DESC LIMIT 1;
    IF action='workspace' AND p->>'actor'=primary_actor THEN
        RETURN true;
    END IF;
    RETURN p->>'actor' = CASE WHEN coalesce(delegated,false) THEN relief_actor ELSE primary_actor END;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.local_workflow_scope(jsonb) FROM PUBLIC;

CREATE FUNCTION case_ledger.department_workspace(p jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    department text := p->>'role';
    result jsonb;
BEGIN
    IF p->>'actor' IS NULL OR department IS NULL OR department !~ '^[a-z][a-z0-9-]{0,31}$' OR
       p->>'actor' NOT IN ('synthetic-department-' || department, 'synthetic-relief:' || department) THEN
        RETURN NULL;
    END IF;
    WITH permitted AS MATERIALIZED (
        SELECT case_ledger.read_local_workflow(p || jsonb_build_object('id',c.id,'department_workspace','1',
            'request',jsonb_build_object('action','workspace','department',department))) AS record
        FROM case_ledger.cases c JOIN case_ledger.local_workflows w ON w.case_id=c.id
        WHERE w.policy->>'department_workspace'='1' AND w.policy->'tasks' ? department
          AND c.osc_owner_ref='synthetic-osc-queue' AND c.data_classification='internal'
        ORDER BY c.id
    )
    SELECT coalesce(jsonb_agg(record ORDER BY record->>'id'),'[]'::jsonb) INTO result
    FROM permitted WHERE record IS NOT NULL;
    RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION case_ledger.department_workspace(jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION case_ledger.department_workspace(jsonb) TO helpconnect_case_api;
COMMIT;
