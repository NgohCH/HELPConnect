"""WF-01/WF-02 synthetic department coordination at its normal HTTP boundary."""
from pathlib import Path
from unittest.mock import patch
import unittest

import test_t005_workflow as fixture
from app.workflow import SlaPolicy


class DepartmentCoordinationTest(unittest.TestCase):
    create_ledger = fixture.WorkflowTest.create_ledger
    request = fixture.WorkflowTest.request
    start = fixture.WorkflowTest.start
    submit = fixture.WorkflowTest.submit
    command = fixture.WorkflowTest.command

    def setUp(self):
        self.ledger = self.create_ledger()
        fixture.upgrade_workflow_fixture(self.ledger, after=3)
        migration = Path("db/migrations/029_department_coordination.sql")
        self.ledger.query(migration.read_text())
        self.ledger.query(Path("db/migrations/053_department_task_cover.sql").read_text())
        with patch.dict("os.environ", HELP_SYNTHETIC_DEPARTMENT_WORKSPACE="1", HELP_SYNTHETIC_TASK_COVER="1"):
            self.start(workflow_policy=SlaPolicy(), access_check=lambda: "fixture-a", task_rules={
                "finance": {"ola_seconds": 600},
                "registry": {"ola_seconds": 1},
                "library": {"ola_seconds": 120},
                "it": {"ola_seconds": 600, "prerequisites": ["finance","registry"], "connector": "check"}
            })
        self.submit()

    def board(self, token="synthetic-library"):
        return self.request("GET", "/department/tasks", token=token)

    def test_wf_02_lead_sees_fourth_department_and_separate_clocks(self):
        self.assertEqual(self.request("GET", "/department")[0], 200)
        status, board = self.board()
        self.assertEqual(status, 200)
        self.assertEqual(board["department"], "library")
        self.assertEqual(board["totals"], {"backlog": 1, "overdue": 0, "handoffs": 0, "waiting": 0})
        task, = board["tasks"]
        self.assertEqual(task["status"], "assigned")
        self.assertEqual(task["ola"]["threshold_seconds"], 120)
        self.assertGreaterEqual(task["case_elapsed_seconds"], 0)
        self.assertNotIn("requester_ref", task)
        self.assertEqual(self.board("synthetic-agent")[0], 404)
        self.assertEqual(self.board("synthetic-housing")[1]["tasks"], [])
        self.assertEqual(self.board("synthetic-it")[1]["totals"]["waiting"], 1)

    def test_wf_02_delegation_wait_escalation_and_return_keep_clocks_and_scope(self):
        before = self.board()[1]["tasks"][0]
        self.assertEqual(self.command("delegate","library","handoff",1,reason="Synthetic rota")[0], 200)
        self.assertEqual(self.command("start","library","old-owner",2)[0], 404)
        self.assertEqual(self.command("wait","relief:library","wait",2,reason="Synthetic equipment",
                                      next_action="Check equipment")[0], 200)
        board = self.board()[1]
        self.assertEqual(board["totals"], {"backlog": 1,"overdue": 0,"handoffs": 1,"waiting": 1})
        self.assertEqual(board["tasks"][0]["ola"]["deadline"], before["ola"]["deadline"])
        self.assertEqual(self.command("start","relief:library","waiting-owner",3)[0], 409)
        self.assertEqual(self.command("escalate_task","relief:library","escalate",3,reason="Synthetic delay",
                                      next_action="Contact OSC")[0], 200)
        self.assertTrue(self.board()[1]["tasks"][0]["escalated"])
        osc = self.request("GET", self.path, token="synthetic-agent")[1]
        self.assertEqual(osc["owner"], "synthetic-osc-queue")
        self.assertEqual([(r["department"],r["next_action"]) for r in osc["osc_reviews"]
                          if r["reason"] == "department_escalation"], [("library","Contact OSC")])
        self.assertEqual(self.command("resume_task","relief:library","resume",4)[0], 200)
        self.assertEqual(self.command("return","relief:library","return",5,reason="Rota complete")[0], 200)
        self.assertEqual(self.board("synthetic-relief:library")[1]["tasks"], [])
        self.assertEqual(self.command("start","relief:library","lost-scope",6)[0], 404)
        self.assertEqual(self.command("start","library","current-owner",6)[0], 200)
        self.assertEqual(self.command("reject","library","refusal",7,reason="Synthetic referral")[0], 200)
        self.assertEqual(self.board()[1]["totals"], {"backlog": 0,"overdue": 0,"handoffs": 2,"waiting": 0})

    def test_wf_02_overdue_and_dependency_counts_follow_authoritative_tasks(self):
        from time import monotonic, sleep
        deadline = monotonic() + 5
        while not self.board("synthetic-registry")[1]["totals"]["overdue"] and monotonic() < deadline:
            sleep(0.2)
        self.assertEqual(self.board("synthetic-registry")[1]["totals"]["overdue"], 1)
        for role, version in (("finance",1), ("registry",3)):
            self.assertEqual(self.command("start",role,f"start-{role}",version)[0], 200)
            self.assertEqual(self.command("complete",role,f"complete-{role}",version+1,evidence="fixture-a")[0], 200)
        self.assertEqual(self.board("synthetic-registry")[1]["totals"]["overdue"], 0)
        it = self.board("synthetic-it")[1]
        self.assertEqual(it["totals"]["waiting"], 0)
        self.assertEqual(it["tasks"][0]["status"], "assigned")

    def test_wf_02_teammate_can_take_over_in_progress_task(self):
        self.assertEqual(self.command("start", "library", "start-for-cover", 1)[0], 200)
        before, = self.board()[1]["tasks"]
        self.assertEqual(before["status"], "in_progress")
        cover = "/department/tasks?work=team"
        code, board = self.request("GET", cover, token="synthetic-relief:library")
        self.assertEqual(code, 200)
        self.assertEqual(len(board["tasks"]), 1, "The eligible teammate should see the task available for cover")
        visible, = board["tasks"]
        self.assertIn("take_over_task", visible["actions"])
        self.assertEqual(self.request("GET", cover, token="synthetic-relief:housing")[1]["tasks"], [])
        from concurrent.futures import ThreadPoolExecutor

        def take_over(key):
            return self.command("take_over_task", "relief:library", key, 2, reason="Covering an absent teammate")

        with ThreadPoolExecutor(max_workers=2) as workers:
            results = dict(zip(("cover-1", "cover-2"), workers.map(take_over, ("cover-1", "cover-2"))))
        self.assertEqual(sorted(result[0] for result in results.values()), [200, 409])
        winner, = [key for key, result in results.items() if result[0] == 200]
        self.assertEqual(take_over(winner), results[winner])
        self.assertEqual(self.request("GET", "/department/tasks?work=mine", token="synthetic-library")[1]["tasks"], [])
        after, = self.request("GET", "/department/tasks?work=mine", token="synthetic-relief:library")[1]["tasks"]
        self.assertEqual((after["case_id"], after["status"], after["ola"]["deadline"]),
                         (before["case_id"], before["status"], before["ola"]["deadline"]))
        self.assertEqual((after["handoff"]["actor"], after["handoff"]["assignee"], after["handoff"]["reason"]),
                         ("synthetic-relief:library", "synthetic-relief:library", "Covering an absent teammate"))
        self.assertEqual(self.request("GET", self.path, token="synthetic-agent")[1]["owner"], "synthetic-osc-queue")

    def test_wf_02_lead_handoff_replays_and_cannot_commit_without_an_outbox_event(self):
        self.assertEqual(self.command("start", "library", "start-for-handoff", 1)[0], 200)
        self.ledger.query("""
            CREATE FUNCTION case_ledger.suppress_task_handoff_event() RETURNS trigger
            LANGUAGE plpgsql AS $$ BEGIN RETURN NULL; END $$;
            CREATE TRIGGER suppress_task_handoff_event BEFORE INSERT ON case_ledger.outbox
            FOR EACH ROW WHEN (NEW.event_type='case.workflow_updated')
            EXECUTE FUNCTION case_ledger.suppress_task_handoff_event();
        """)

        def handoff():
            return self.command("delegate", "library", "retryable-cover", 2, reason="Cover arranged by lead")

        self.assertEqual(handoff()[0], 503)
        self.assertEqual(self.board()[1]["tasks"][0]["version"], 2)
        self.ledger.query("DROP TRIGGER suppress_task_handoff_event ON case_ledger.outbox")
        self.ledger.query("""
            CREATE TRIGGER suppress_task_handoff_version BEFORE UPDATE ON case_ledger.cases
            FOR EACH ROW WHEN (NEW.version=OLD.version+1)
            EXECUTE FUNCTION case_ledger.suppress_task_handoff_event();
        """)
        self.assertEqual(handoff()[0], 503)
        self.assertEqual(self.board()[1]["tasks"][0]["version"], 2)
        self.ledger.query("DROP TRIGGER suppress_task_handoff_version ON case_ledger.cases")
        result = handoff()
        self.assertEqual(result[0], 200)
        self.assertEqual(handoff(), result)
        self.assertEqual(self.command("wait", "library", "new-old-owner-action", 3, reason="Old duty",
                                      next_action="Check the supply")[0], 404)

    def test_wf_02_disabled_and_older_workflows_stay_outside_workspace(self):
        before = self.board()[1]["tasks"][0]
        with patch.dict("os.environ", HELP_SYNTHETIC_DEPARTMENT_WORKSPACE="0"):
            self.start(workflow_policy=SlaPolicy())
        self.assertEqual(self.board()[0], 401)
        status, old = self.request("POST", "/cases", token="synthetic-a", key="ordinary-workflow",
                                   body={"text":"Synthetic access","category":"moodle-access"})
        self.assertEqual(status, 201)
        with patch.dict("os.environ", HELP_SYNTHETIC_DEPARTMENT_WORKSPACE="1"):
            self.start(workflow_policy=SlaPolicy())
        self.assertEqual([t["case_id"] for t in self.board("synthetic-finance")[1]["tasks"]], [before["case_id"]])
        self.path = "/cases/" + old["id"] + "/workflow"
        self.assertEqual(self.request("GET", self.path, token="synthetic-agent")[0], 404)
        self.assertEqual(self.command("delegate","finance","older",1,reason="Synthetic request")[0], 404)

    def test_wf_02_racing_assignment_and_start_commits_one_version(self):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as workers:
            handoff = workers.submit(self.command, "delegate","library","handoff",1,reason="Synthetic duty")
            start = workers.submit(self.command, "start","library","starting",1)
            outcomes = [handoff.result()[0],start.result()[0]]
        self.assertEqual(outcomes.count(200), 1)
        self.assertIn(next(code for code in outcomes if code != 200), (404,409))
        task = self.board()[1]["tasks"][0]
        self.assertEqual(task["version"], 2)
        self.assertEqual(task["on_relief"], outcomes[0] == 200)

    def test_wf_02_unknown_writer_quarantines_enrolled_case(self):
        case_id = self.board()[1]["tasks"][0]["case_id"]
        self.ledger.query("""
            INSERT INTO case_ledger.local_workflow_actions
                (case_id,version,actor_ref,idempotency_key,request,outcome,response,occurred_at)
            VALUES (:'id',2,'synthetic-fixture','prior-writer','{"action":"start","department":"library"}',
                '{"contract":2}','{}',clock_timestamp());
        """, id=case_id)
        self.assertEqual(self.board()[1]["tasks"], [])
        self.assertEqual(self.request("GET", self.path, token="synthetic-agent")[0], 404)
        self.assertEqual(self.command("start","library","old-history",1)[0], 404)
        rollback = self.ledger.run_sql(Path("db/rollback/029_department_coordination.sql").read_text())
        self.assertNotEqual(rollback.returncode, 0)
        self.assertIn("HC006",rollback.stderr)
