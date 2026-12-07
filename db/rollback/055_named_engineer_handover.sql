BEGIN;
LOCK TABLE case_ledger.pilot_it_handovers IN ACCESS EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM case_ledger.pilot_it_handovers) THEN
        RAISE EXCEPTION 'Named engineer handover history exists. Turn off the feature and retain the ledger.';
    END IF;
END;
$$;
DROP FUNCTION case_ledger.pilot_engineer_continuity(jsonb);
DROP FUNCTION case_ledger.pilot_it_handover(jsonb);
DROP FUNCTION case_ledger.department_workspace(jsonb);
ALTER FUNCTION case_ledger.department_workspace_before_named_it(jsonb) RENAME TO department_workspace;
GRANT EXECUTE ON FUNCTION case_ledger.department_workspace(jsonb) TO helpconnect_case_api;
DROP FUNCTION case_ledger.run_named_it_check(jsonb);
DROP FUNCTION case_ledger.append_local_workflow(jsonb);
DROP FUNCTION case_ledger.append_workflow_with_named_it(jsonb);
ALTER FUNCTION case_ledger.append_workflow_before_named_it(jsonb) RENAME TO append_local_workflow;
GRANT EXECUTE ON FUNCTION case_ledger.append_local_workflow(jsonb) TO helpconnect_case_api;
DROP FUNCTION case_ledger.read_workflow_without_service_clock(jsonb);
ALTER FUNCTION case_ledger.read_workflow_before_named_it(jsonb) RENAME TO read_workflow_without_service_clock;
DROP FUNCTION case_ledger.named_it_task_receipt(jsonb);
DROP VIEW case_ledger.pending_named_it_checks;
DROP TABLE case_ledger.named_it_checks;
DROP FUNCTION case_ledger.local_workflow_scope(jsonb);
ALTER FUNCTION case_ledger.local_workflow_scope_before_named_it(jsonb) RENAME TO local_workflow_scope;
DROP VIEW case_ledger.active_pilot_it_work;
ALTER VIEW case_ledger.active_pilot_it_work_before_handover RENAME TO active_pilot_it_work;
DROP VIEW case_ledger.pilot_it_reply_targets;
DROP VIEW case_ledger.pilot_it_continuity;
DROP VIEW case_ledger.pilot_it_handover_targets;
DROP TABLE case_ledger.pilot_it_handovers;
COMMIT;
