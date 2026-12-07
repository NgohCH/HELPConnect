BEGIN;
LOCK TABLE case_ledger.case_service_policy, case_ledger.service_alerts IN SHARE ROW EXCLUSIVE MODE;
DO $$
BEGIN
    IF EXISTS (SELECT FROM case_ledger.service_alerts WHERE policy_version IS NOT NULL) THEN
        RAISE EXCEPTION 'Preserve published clock schedules and delivery history' USING ERRCODE='HC006';
    END IF;
END;
$$;
DROP FUNCTION case_ledger.process_notification(jsonb);
ALTER FUNCTION case_ledger.deliver_queued_notification(jsonb) RENAME TO process_notification;
GRANT EXECUTE ON FUNCTION case_ledger.process_notification(jsonb) TO helpconnect_notification_worker;
DROP FUNCTION case_ledger.service_alert_command(jsonb);
ALTER FUNCTION case_ledger.manual_service_alert_command(jsonb) RENAME TO service_alert_command;
GRANT EXECUTE ON FUNCTION case_ledger.service_alert_command(jsonb) TO helpconnect_notification_admin;
DROP FUNCTION case_ledger.read_local_workflow(jsonb);
ALTER FUNCTION case_ledger.read_workflow_without_service_clock(jsonb) RENAME TO read_local_workflow;
GRANT EXECUTE ON FUNCTION case_ledger.read_local_workflow(jsonb) TO helpconnect_case_api;
DROP FUNCTION case_ledger.service_targets(uuid,timestamptz);
DROP FUNCTION case_ledger.service_target_result(timestamptz,timestamptz,timestamptz,timestamptz);
DROP TRIGGER schedule_pinned_clock ON case_ledger.case_service_policy;
DROP FUNCTION case_ledger.schedule_pinned_clock();
DROP FUNCTION case_ledger.enrol_service_clock(uuid);
ALTER TABLE case_ledger.service_alerts DROP COLUMN policy_version;
COMMIT;
