BEGIN;

-- The acceptance and workflow audit must stay together on populated fixtures.
LOCK TABLE case_ledger.local_workflows IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM case_ledger.local_workflows) THEN
        RAISE EXCEPTION 'Preserve populated workflow data with its matching revision';
    END IF;
END;
$$;

DROP FUNCTION case_ledger.append_local_workflow(jsonb);
DROP FUNCTION case_ledger.read_local_workflow(jsonb);
DROP FUNCTION case_ledger.local_workflow_scope(jsonb);
DROP FUNCTION case_ledger.submit_local_workflow(jsonb);
DROP FUNCTION IF EXISTS case_ledger.can_verify_local_remedy(uuid, text);
DROP TABLE IF EXISTS case_ledger.remedy_delegations;
DROP TABLE case_ledger.local_workflow_actions;
DROP TABLE case_ledger.local_workflows;

COMMIT;
