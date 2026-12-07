"""WF-01 preview uses an isolated synthetic case in the ordinary rules engine."""
import unittest
from unittest.mock import patch

import test_case_api

POLICY = {"label":"Moodle access","route":"general","response_seconds":120,"resolution_seconds":3600,
          "remedy_department":"it","knowledge":[],"tasks":{
              "finance":{"ola_seconds":240},"registry":{"ola_seconds":360},
              "it":{"ola_seconds":600,"prerequisites":["finance","registry"],"connector":"evidence"}}}


class PolicyPreviewTest(unittest.TestCase):
    create_ledger = test_case_api.CaseApiTest.create_ledger
    start_api = test_case_api.CaseApiTest.start_api
    request = test_case_api.CaseApiTest.request

    def setUp(self):
        self.ledger = self.create_ledger()
        with patch.dict("os.environ", HELP_SYNTHETIC_POLICY_PREVIEW="1",HELP_SYNTHETIC_SERVICE_ADMIN="0"):
            self.server = self.start_api(self.ledger.database)

    def preview(self, scenario, *, policy=POLICY, role="synthetic-service-admin"):
        return self.request("POST","/admin/policy-preview/moodle-access",token=role,
                            body={"policy":policy,"scenario":scenario})

    def test_wf_01_preview_parallel_join_and_refusal_without_writes(self):
        expected = {"kind":"ordinary"}
        status, result = self.preview(expected)
        self.assertEqual(status,200)
        self.assertEqual(result["initial"],{"finance":"assigned","registry":"assigned","it":"blocked"})
        self.assertEqual(result["final"]["it"]["status"],"completed")
        self.assertEqual(result["final"]["it"]["ola_seconds"],600)
        self.assertEqual(result["final"]["it"]["prerequisites"],["finance","registry"])
        self.assertEqual(result["rounds"],[["finance","registry"],["it"]])
        self.assertEqual(self.preview(expected),(200,result))
        status, exception = self.preview({"kind":"refusal","department":"finance"})
        self.assertEqual(status,200)
        self.assertEqual(exception["final"]["finance"]["status"],"rejected")
        self.assertEqual(exception["final"]["it"]["status"],"blocked")
        self.assertEqual(exception["final"]["it"]["block"],"ownership_rejected")
        self.assertEqual(exception["reviews"],["ownership_rejected"])
        self.assertEqual(self.ledger.counts(),[0,0,0])

    def test_wf_01_preview_checks_actor_scenario_catalogue_and_feature_switch(self):
        self.assertEqual(self.preview({"kind":"ordinary"},role="synthetic-a")[0],403)
        self.assertEqual(self.preview({"kind":"ordinary"},role="")[0],401)
        self.assertEqual(self.preview({"kind":"refusal","department":"unknown"})[0],400)
        self.assertEqual(self.preview({"kind":"ordinary","case_id":"external-record"})[0],400)
        cyclic = dict(POLICY,tasks={**POLICY["tasks"],"finance":{"ola_seconds":60,"prerequisites":["it"]}})
        self.assertEqual(self.preview({"kind":"ordinary"},policy=cyclic)[0],400)
        self.assertEqual(self.preview({"kind":"ordinary"},policy=dict(POLICY,route="grievance"))[0],400)
        with patch.dict("os.environ",HELP_SYNTHETIC_POLICY_PREVIEW="0",HELP_SYNTHETIC_SERVICE_ADMIN="1"):
            self.server = self.start_api(self.ledger.database)
        self.assertEqual(self.preview({"kind":"ordinary"})[0],404)
        self.assertEqual(self.ledger.counts(),[0,0,0])

    def test_wf_01_historical_policy_preview_preserves_active_version_and_ledger(self):
        from pathlib import Path
        import test_t006_intake
        import test_t005_workflow
        test_t006_intake.IntakeJourneyTest.apply_intake_migrations(self,self.ledger)
        test_t005_workflow.upgrade_workflow_fixture(self.ledger,after=3)
        for name in ("015_synthetic_notifications","022_case_conversation","030_service_notifications","031_service_configuration"):
            self.ledger.query(Path(f"db/migrations/{name}.sql").read_text())
        with patch.dict("os.environ",HELP_SYNTHETIC_SERVICE_ADMIN="1",HELP_SYNTHETIC_POLICY_PREVIEW="1"):
            self.server = self.start_api(self.ledger.database)
        path = "/admin/services/moodle-access"
        revised = {**POLICY, "tasks":{**POLICY["tasks"],"finance":{"ola_seconds":999}}}
        for index,policy in enumerate((POLICY,revised)):
            self.assertEqual(self.request("POST",path,token="synthetic-service-admin",key=f"publish-{index}",
                                          body={"expected_version":index,"policy":policy})[0],201)
        history = self.request("GET",path,token="synthetic-service-admin")
        original = history[1][1]["policy"]
        with patch("app.case_api.postgres_fixture",side_effect=AssertionError("Preview touched a database boundary")):
            status, previous = self.preview({"kind":"ordinary"},policy=original)
            self.assertEqual(status,200)
            self.assertEqual(previous["final"]["finance"]["ola_seconds"],240)
        self.assertEqual(self.request("GET",path,token="synthetic-service-admin"),history)
        self.assertEqual(self.ledger.counts(),[0,0,0])
        self.assertEqual(self.ledger.query("""
            SELECT (SELECT count(*) FROM case_ledger.local_workflow_actions),
                   (SELECT count(*) FROM case_ledger.notification_fixture_receipts),
                   (SELECT count(*) FROM case_ledger.service_admin_actions);
        """),"0|0|0")
