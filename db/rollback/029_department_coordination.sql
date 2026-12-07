BEGIN;
LOCK TABLE case_ledger.local_workflows IN SHARE ROW EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM case_ledger.local_workflows WHERE policy->>'department_workspace'='1') THEN
        RAISE EXCEPTION 'Preserve enrolled department workflow history' USING ERRCODE='HC006';
    END IF;
END;
$$;
DROP FUNCTION case_ledger.department_workspace(jsonb);
DROP FUNCTION case_ledger.local_workflow_scope(jsonb);
ALTER FUNCTION case_ledger.local_workflow_scope_v005(jsonb) RENAME TO local_workflow_scope;
COMMIT;
