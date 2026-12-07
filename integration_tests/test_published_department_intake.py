"""WF-01, WF-02, COMM-01 and OPS-01 across published intake, service clocks and delivery."""
from pathlib import Path
from unittest.mock import patch
import unittest

import test_case_api
import test_t005_workflow
import test_t006_intake
from app.workflow import SlaPolicy


class PublishedDepartmentIntakeTest(unittest.TestCase):
    create_ledger = test_case_api.CaseApiTest.create_ledger
    request = test_case_api.CaseApiTest.request

    def setUp(self):
        self.ledger = self.create_ledger()
        test_t005_workflow.upgrade_workflow_fixture(self.ledger, after=3)
        test_t006_intake.IntakeJourneyTest.apply_intake_migrations(self,self.ledger)
        for name in ("014_synthetic_survey_referrals","015_synthetic_notifications",
                     "021_verified_intake_and_survey_receipts","022_case_conversation",
                     "025_agent_queue","026_agent_assignment_and_activity",
                     "029_department_coordination","030_service_notifications","031_service_configuration",
                     "032_assignment_notification", "033_published_department_intake",
                     "037_published_service_clocks", "039_current_delivery_scope"):
            self.ledger.query(Path(f"db/migrations/{name}.sql").read_text())
        with patch.dict("os.environ", HELP_SYNTHETIC_SERVICE_ADMIN="1", HELP_SYNTHETIC_DEPARTMENT_ENROLMENT="1"):
            test_t006_intake.IntakeJourneyTest.start_intake(self,self.ledger.database)
            self.intake = self.server
        with patch.dict("os.environ", HELP_SYNTHETIC_INTAKE="0", HELP_SYNTHETIC_SERVICE_ADMIN="1",
                        HELP_SYNTHETIC_DEPARTMENT_WORKSPACE="1"):
            test_t005_workflow.WorkflowTest.start(self,workflow_policy=SlaPolicy(),
                                                access_check=lambda: "fixture-a")
            self.departments = self.server

    def publish(self, version, seconds, *, response=120, resolution=3600):
        self.server = self.intake
        return self.request("POST","/admin/services/moodle-access",token="synthetic-service-admin",
                            key=f"publish-{version}",body={"expected_version":version, "policy":{
                                "label":"Moodle access","route":"general","response_seconds":response,
                                "resolution_seconds":resolution,"remedy_department":"library",
                                "tasks":{"finance":{"ola_seconds":seconds},
                                         "library":{"ola_seconds":360,"prerequisites":["finance"]}},
                                "knowledge":[]}})

    def student(self, key, service="moodle"):
        self.server = self.intake
        return self.request("POST","/intake/cases",token="synthetic-a",key=key,
                            body={"category":"access","answers":{"affected_service":service},
                                  "text":"Synthetic sign-in problem"})

    def test_published_tasks_belong_to_original_intake_and_keep_policy_version(self):
        self.assertEqual(self.publish(0,87)[0],201)
        result = self.student("student")
        self.assertEqual(result[0],201)
        case_id = result[1]["id"]
        self.assertEqual(self.request("GET",f"/cases/{case_id}/workflow",token="synthetic-agent")[0],404)
        self.server = self.departments
        status, board = self.request("GET","/department/tasks",token="synthetic-finance")
        self.assertEqual(status,200)
        self.assertEqual([row["case_id"] for row in board["tasks"]],[case_id])
        self.assertEqual(board["tasks"][0]["ola"]["threshold_seconds"],87)
        library = self.request("GET","/department/tasks",token="synthetic-library")[1]
        self.assertEqual(library["totals"]["waiting"],1)
        self.assertEqual(self.publish(1,219)[0],201)
        self.assertEqual(self.student("student"),result)
        self.assertEqual(self.ledger.counts(),[1,1,1])
        self.assertEqual(self.ledger.query("SELECT service,version FROM case_ledger.case_service_policy"),"moodle-access|1")
        self.server = self.departments
        direct = self.request("POST","/cases",token="synthetic-a",key="direct",
                              body={"text":"Direct synthetic intake","category":"moodle-access"})
        self.assertEqual(direct[0],201)
        board = self.request("GET","/department/tasks",token="synthetic-finance")[1]
        thresholds = {t["case_id"]: t["ola"]["threshold_seconds"] for t in board["tasks"]}
        self.assertEqual(thresholds,{case_id:87,direct[1]["id"]:219})
        self.assertEqual(self.request("GET","/intake",token="synthetic-a")[0],404)

        path = f"/cases/{case_id}/workflow"
        for version, action, fields in ((1,"start",{}),(2,"complete",{"evidence":"fixture-a"})):
            self.assertEqual(self.request("POST",path,token="synthetic-finance",key=action,
                                          body={"action":action,"expected_version":version,**fields})[0],200)
        library = self.request("GET","/department/tasks",token="synthetic-library")[1]
        self.assertEqual(next(t["status"] for t in library["tasks"] if t["case_id"]==case_id),"assigned")
        for version,(role,action,fields) in enumerate((
            ("library","start",{}), ("library","complete",{}),
            ("agent","transition",{"target":"triaged"}), ("agent","transition",{"target":"assigned"}),
            ("agent","transition",{"target":"in_progress"}),
            ("agent","transition",{"target":"resolved","evidence":"synthetic-access-restored"}),
        ),start=3):
            status, _ = self.request("POST",path,token=f"synthetic-{role}",key=f"step-{version}",
                                     body={"action":action,"expected_version":version,**fields})
            self.assertEqual(status,200)
        resolution = self.request("GET",path,token="synthetic-agent")[1]["sla"]["service_targets"]["resolution"]
        self.assertEqual(resolution["status"],"met")
        self.assertIsNotNone(resolution["finished_at"])

    def test_historical_retry_and_non_moodle_student_stay_outside_workspace(self):
        original = self.student("before-publication")
        self.assertEqual(original[0],201)
        self.assertEqual(self.publish(0,87)[0],201)
        self.assertEqual(self.student("before-publication"),original)
        self.assertEqual(self.student("different-service","student-portal")[0],201)
        self.server = self.departments
        self.assertEqual(self.request("GET","/department/tasks",token="synthetic-finance")[1]["tasks"],[])
        path = "/cases/" + original[1]["id"] + "/workflow"
        self.assertEqual(self.request("GET",path,token="synthetic-agent")[0],404)
        self.assertEqual(self.request("POST",path,token="synthetic-finance",key="old",
                                      body={"action":"start","expected_version":1})[0],404)

    def test_missing_snapshot_rolls_back_case_audit_and_outbox(self):
        self.assertEqual(self.publish(0,87)[0],201)
        self.ledger.query("""
            CREATE FUNCTION public.suppress_department_snapshot() RETURNS trigger LANGUAGE plpgsql
            AS $$ BEGIN RETURN NULL; END $$;
            CREATE TRIGGER suppress_department_snapshot BEFORE INSERT ON case_ledger.local_workflows
                FOR EACH ROW EXECUTE FUNCTION public.suppress_department_snapshot();
        """)
        self.assertEqual(self.student("failure")[0],503)
        self.assertEqual(self.ledger.counts(),[0,0,0])
        self.ledger.query("DROP TRIGGER suppress_department_snapshot ON case_ledger.local_workflows")
        self.assertEqual(self.student("failure")[0],201)
        self.assertEqual(self.ledger.counts(),[1,1,1])

    def test_published_targets_control_clocks_and_automatic_service_alerts(self):
        from datetime import datetime, timedelta
        from app.notification_worker import deliver_next
        self.assertEqual(self.publish(0,87)[0],201)
        case_id = self.student("clock")[1]["id"]
        self.server = self.departments
        status, workflow = self.request("GET",f"/cases/{case_id}/workflow",token="synthetic-agent")
        self.assertEqual(status,200)
        clocks = workflow["sla"]["service_targets"]
        origin = datetime.fromisoformat(workflow["accepted_at"])
        self.assertEqual(datetime.fromisoformat(clocks["response"]["due_at"]),origin+timedelta(seconds=120))
        self.assertEqual(datetime.fromisoformat(clocks["resolution"]["due_at"]),origin+timedelta(seconds=3600))
        self.assertEqual(clocks["response"]["status"],"pending")
        board = self.request("GET","/department/tasks",token="synthetic-finance")[1]
        self.assertEqual(board["tasks"][0]["service_targets"],clocks)
        self.assertEqual(self.publish(1,219,response=600,resolution=7200)[0],201)
        for seconds, kind in ((119,None),(120,"warning"),(3599,None),(3600,"escalated"),(3601,None)):
            observation = (origin+timedelta(seconds=seconds)).isoformat()
            # Consume the original acceptance before observing its service thresholds.
            if seconds == 119:
                self.assertEqual(deliver_next(self.ledger.database)["state"],"delivered")
            result = deliver_next(self.ledger.database, at=observation)
            self.assertEqual(result["state"], "delivered" if kind else "idle")
            if kind:
                self.assertEqual(self.ledger.query("""
                    SELECT s.kind FROM case_ledger.service_alert_steps s
                    JOIN case_ledger.notification_fixture_receipts r ON r.event_id=s.event_id
                    WHERE s.event_id=:'event' AND r.recipient_ref='synthetic-osc-agent';
                """,event=result["event_id"]),kind)

    def test_public_response_satisfies_only_its_target_and_withdrawal_stops_escalation(self):
        from datetime import datetime,timedelta
        from app.notification_worker import deliver_next
        self.assertEqual(self.publish(0,87)[0],201)
        case_id = self.student("public-response")[1]["id"]
        path = f"/intake/cases/{case_id}/conversation"
        for role,kind in (("synthetic-agent","internal_note"),("synthetic-a","reply")):
            self.assertEqual(self.request("POST",path,token=role,key=role,
                                          body={"kind":kind,"text":"Synthetic conversation"})[0],201)
        self.server = self.departments
        view = self.request("GET",f"/cases/{case_id}/workflow",token="synthetic-agent")[1]
        self.assertEqual(view["sla"]["service_targets"]["response"]["status"],"pending")
        origin = datetime.fromisoformat(view["accepted_at"])
        self.server = self.intake
        self.assertEqual(self.request("POST",path,token="synthetic-agent",key="public",
                                      body={"kind":"reply","text":"Synthetic public reply"})[0],201)
        self.server = self.departments
        clocks = self.request("GET",f"/cases/{case_id}/workflow",token="synthetic-agent")[1]["sla"]["service_targets"]
        self.assertEqual((clocks["response"]["status"],clocks["resolution"]["status"]),("met","pending"))
        observed = (origin+timedelta(seconds=121)).isoformat()
        for _ in range(5):
            if deliver_next(self.ledger.database,at=observed)["state"] == "idle": break
        self.assertEqual(self.ledger.query("SELECT count(*) FROM case_ledger.service_alert_steps"),"0")
        self.server = self.intake
        self.assertEqual(self.request("DELETE",f"/cases/{case_id}",token="synthetic-a",key="withdraw",
                                      body={"expected_version":1,"reason":"Synthetic withdrawal"})[0],200)
        self.server = self.departments
        clocks = self.request("GET",f"/cases/{case_id}/workflow",token="synthetic-agent")[1]["sla"]["service_targets"]
        self.assertEqual((clocks["response"]["status"],clocks["resolution"]["status"]),("met","stopped"))
        deliver_next(self.ledger.database,at=(origin+timedelta(seconds=3601)).isoformat())
        self.assertEqual(self.ledger.query("SELECT count(*) FROM case_ledger.service_alert_steps"),"0")

    def test_policy_clock_upgrade_uses_original_pin_and_preserves_populated_schedules(self):
        rollback = Path("db/rollback/037_published_service_clocks.sql").read_text()
        self.ledger.query(rollback)
        self.assertEqual(self.publish(0,87)[0],201)
        case_id = self.student("before-clock-upgrade")[1]["id"]
        self.assertEqual(self.publish(1,219,response=180,resolution=7200)[0],201)
        self.ledger.query(Path("db/migrations/037_published_service_clocks.sql").read_text())
        self.server = self.departments
        view = self.request("GET",f"/cases/{case_id}/workflow",token="synthetic-agent")[1]
        self.assertEqual(view["sla"]["service_targets"]["version"],1)
        self.assertEqual(self.ledger.query("SELECT extract(epoch from (escalate_at-warn_at))::int FROM case_ledger.service_alerts"),
                         "3480")
        refused = self.ledger.run_sql(rollback)
        self.assertNotEqual(refused.returncode,0)
        self.assertIn("HC006",refused.stderr)

    def test_manual_alert_remains_independent_and_worker_rechecks_current_clock_scope(self):
        from datetime import datetime, timedelta
        from uuid import uuid4
        from app.notification_worker import deliver_next, service_alert

        self.assertEqual(self.publish(0,87)[0],201)
        case_id = self.student("clock-scope")[1]["id"]
        self.server = self.departments
        view = self.request("GET",f"/cases/{case_id}/workflow",token="synthetic-agent")[1]
        origin = datetime.fromisoformat(view["accepted_at"])
        db = self.ledger.database
        self.assertEqual(deliver_next(db)["state"],"delivered")
        manual = str(uuid4())
        self.assertEqual(service_alert(db,manual,"schedule",case_id=case_id,warn_at=origin.isoformat(),
                                       escalate_at=(origin+timedelta(seconds=60)).isoformat())["state"],"scheduled")
        self.assertEqual(service_alert(db,manual,"observe",at=origin.isoformat())["state"],"warning")
        self.assertEqual(deliver_next(db)["state"],"delivered")
        self.ledger.query("UPDATE case_ledger.cases SET osc_owner_ref='synthetic-other-queue' WHERE id=:'id'",id=case_id)
        self.assertEqual(deliver_next(db,at=(origin+timedelta(seconds=3601)).isoformat())["state"],"idle")
        self.assertEqual(self.ledger.query("""
            SELECT count(*) FROM case_ledger.service_alert_steps s JOIN case_ledger.service_alerts w ON w.id=s.alert_id
            WHERE w.policy_version IS NOT NULL;
        """),"0")
